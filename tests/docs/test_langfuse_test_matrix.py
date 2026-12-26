"""Every row of the Langfuse test matrix is backed by what it names, or says untested.

A row may cite an offline test that exists, a check of the live script that a recorded
run printed as ``PASS``, or the recorded overhead measurement. A claim with none of these
must say ``untested``.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "docs" / "integrations" / "langfuse-test-matrix.md"
CHECK = REPO / "integrations" / "langfuse" / "live" / "check.py"
SECTIONS = ("Privacy", "Tenants", "Reliability", "Performance")
MEASUREMENT = "../../integrations/langfuse/README.md#measure-the-overhead"
_TEST_LINK = re.compile(r"\[`(test_\w+)`\]\(\.\./\.\./(tests/[\w/.-]+\.py)\)")


def _rows(text: str) -> list[tuple[str, str, str, str]]:
    """``(section, claim, status, evidence)`` of every table row below a section heading."""
    rows = []
    section = ""
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:]
        elif section in SECTIONS and line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells[0] != "Claim" and set(cells[0]) != {"-"}:
                assert len(cells) == 3, f"not three cells: {line}"
                rows.append((section, *cells))
    return rows


def _checks() -> set[str]:
    return set(re.findall(r'^@check\("([\w-]+)"', CHECK.read_text(encoding="utf-8"), re.MULTILINE))


def _passed(text: str) -> set[str]:
    """The checks that the recorded output on the page printed as passed."""
    return set(re.findall(r"^PASS  ([\w-]+):", text, re.MULTILINE))


def problem(status: str, evidence: str, passed: set[str]) -> str | None:
    """Why *evidence* does not back *status*, or None."""
    if status == "untested":
        return None if evidence == "—" else "an untested row names evidence"
    if status == "offline test":
        links = _TEST_LINK.findall(evidence)
        if not links:
            return "no test is named"
        for name, path in links:
            file = REPO / path
            if not file.is_file() or f"def {name}(" not in file.read_text(encoding="utf-8"):
                return f"there is no test {name} in {path}"
        return None
    if status == "live run":
        names = re.findall(r"`([\w-]+)`", evidence)
        if not names:
            return "no check is named"
        for name in names:
            if name not in _checks():
                return f"the live script has no check {name}"
            if name not in passed:
                return f"the recorded run does not show {name} as passed"
        return None
    if status == "measured":
        return None if MEASUREMENT in evidence else "the measurement is not linked"
    return f"unknown status {status!r}"


def test_every_row_is_backed_by_what_it_names() -> None:
    text = PAGE.read_text(encoding="utf-8")
    passed = _passed(text)
    wrong = [
        (claim, found)
        for _, claim, status, evidence in _rows(text)
        if (found := problem(status, evidence, passed))
    ]
    assert not wrong


def test_each_of_the_four_areas_has_rows_and_says_what_is_untested() -> None:
    rows = _rows(PAGE.read_text(encoding="utf-8"))
    for section in SECTIONS:
        statuses = [status for s, _, status, _ in rows if s == section]
        assert len(statuses) >= 3, section
        assert "untested" in statuses, section


@pytest.mark.parametrize(
    ("status", "evidence"),
    [
        ("offline test", "[`test_that_nobody_wrote`](../../tests/interop/test_otlp_delivery.py)"),
        ("offline test", "[`test_a_full_queue_refuses_at_once`](../../tests/interop/gone.py)"),
        ("offline test", "we tried it"),
        ("live run", "`no-such-check`"),
        ("live run", "`scores`"),  # exists, but the run given here did not pass it
        ("measured", "it felt fast"),
        ("untested", "`server-down`"),
        ("works", "—"),
    ],
)
def test_a_claim_without_its_evidence_is_refused(status: str, evidence: str) -> None:
    assert problem(status, evidence, passed={"server-down"}) is not None


def test_a_claim_with_its_evidence_is_taken() -> None:
    found = "[`test_a_full_queue_refuses_at_once`](../../tests/interop/test_otlp_delivery.py)"
    assert problem("offline test", found, passed=set()) is None
    assert problem("live run", "`server-down`", passed={"server-down"}) is None
    assert problem("untested", "—", passed=set()) is None
