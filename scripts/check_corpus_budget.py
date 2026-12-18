#!/usr/bin/env python3
"""Warn when the replay fidelity corpus takes five minutes, fail at seven and a half.

Reads the JUnit XML report of the CI step that runs ``tests/replay/fidelity`` and adds up the
corpus tests' own durations (setup, call and teardown). Other tests in the same report do not
count, and neither does collection. A report that cannot show the duration fails: a missing or
empty result must never read as "within budget".

Usage: ``check_corpus_budget.py <junit.xml>``
"""

from __future__ import annotations

import argparse
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

#: pytest's JUnit ``classname`` is the dotted module path, so this selects the corpus.
CORPUS_PREFIX = "tests.replay.fidelity."
#: Two levels, so runner speed alone does not turn CI red. Measured 2026-12-18 for the whole
#: oracle step, corpus and compatibility tests: 164-275 s over 24 runs on GitHub runners,
#: 193 s on a c7i.8xlarge VM with three more scenarios.
#: At ``WARN_S`` the corpus has outgrown its five-minute target: an annotation, not a failure.
WARN_S = 300.0
#: 1.5 times the target: the job fails.
FAIL_S = 450.0


class CorpusBudgetError(Exception):
    """The report cannot show how long the corpus took."""


def corpus_seconds(report: Path) -> tuple[int, float]:
    """The number of corpus tests in *report* and the sum of their durations in seconds."""
    try:
        root = ET.parse(report).getroot()
        times = [
            float(case.attrib["time"])
            for case in root.iter("testcase")
            if case.get("classname", "").startswith(CORPUS_PREFIX)
        ]
    except (OSError, ET.ParseError, KeyError, ValueError) as exc:
        raise CorpusBudgetError(f"cannot read the durations in {report}: {exc!r}") from exc
    if not times:
        raise CorpusBudgetError(f"{report} holds no corpus test")
    total = sum(times)
    if not math.isfinite(total):
        raise CorpusBudgetError(f"{report} holds a duration that is not a number")
    return len(times), total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the replay fidelity corpus time budget.")
    parser.add_argument("report", type=Path, help="pytest JUnit XML report")
    args = parser.parse_args(argv)
    try:
        count, seconds = corpus_seconds(args.report)
    except CorpusBudgetError as exc:
        print(f"::error::{exc}")
        return 1
    summary = (
        f"{count} replay fidelity tests took {seconds:.1f}s; "
        f"warning at {WARN_S:.0f}s, failure at {FAIL_S:.0f}s"
    )
    if seconds >= FAIL_S:
        print(f"::error::{summary}")
        return 1
    print(f"::warning::{summary}" if seconds >= WARN_S else summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
