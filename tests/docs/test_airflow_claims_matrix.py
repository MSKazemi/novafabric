"""``integrations/airflow/MATRIX.md``: every row names what backs it, and that exists."""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
AIRFLOW = REPO / "integrations" / "airflow"
MATRIX = AIRFLOW / "MATRIX.md"
RECORDED = "## Recorded runs"
REF = re.compile(r"`(test_[\w/]*\.py::test_\w+|live:[\w-]+|run:[\w-]+)`")


def _rows(part: str) -> list[list[str]]:
    """The body rows of every table in *part*."""
    rows, header = [], True
    for line in part.splitlines():
        if not line.startswith("|"):
            header = True
        elif header:
            header = False
        elif not set(line) <= set("|-: "):
            rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def _claims() -> list[list[str]]:
    return _rows(MATRIX.read_text(encoding="utf-8").split(RECORDED)[0])


def _recorded() -> str:
    return MATRIX.read_text(encoding="utf-8").split(RECORDED)[1]


def _live_checks() -> set[str]:
    tree = ast.parse((AIRFLOW / "live" / "check.py").read_text(encoding="utf-8"))
    return {
        node.args[0].value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "check"
        and node.args and isinstance(node.args[0], ast.Constant)
    }


def test_every_row_is_backed_or_says_that_it_is_untested() -> None:
    rows = _claims()
    assert len(rows) > 30
    for case, _, backed_by in rows:
        refs = REF.findall(backed_by)
        assert bool(refs) != backed_by.startswith("untested"), f"{case}: {backed_by!r}"


def test_every_named_test_exists() -> None:
    named = {ref for *_, cell in _claims() for ref in REF.findall(cell) if "::" in ref}
    for ref in named:
        file, _, function = ref.partition("::")
        source = (REPO / "tests" / file).read_text(encoding="utf-8")
        assert re.search(rf"^def {function}\(", source, re.MULTILINE), ref


def test_every_live_row_passed_in_a_recorded_run_and_no_live_check_is_left_out() -> None:
    named = {ref.removeprefix("live:") for *_, cell in _claims()
             for ref in REF.findall(cell) if ref.startswith("live:")}
    passed = set(re.findall(r"`([a-z]+(?:-[a-z]+)+|retries|timeout|killed|deployment)`",
                            _recorded()))
    assert named <= passed, named - passed
    assert named <= _live_checks(), named - _live_checks()
    assert _live_checks() <= named, _live_checks() - named


def test_every_named_run_is_recorded() -> None:
    recorded = {row[0].strip("`") for row in _rows(_recorded())}
    named = {ref for *_, cell in _claims() for ref in REF.findall(cell) if ref.startswith("run:")}
    assert named and named <= recorded, named - recorded


def test_the_readme_leads_to_the_matrix() -> None:
    assert "(MATRIX.md)" in (AIRFLOW / "README.md").read_text(encoding="utf-8")
