#!/usr/bin/env python3
"""Say which measured SLO entries must be measured again soon, before CI turns red.

`tests/bench/test_slo_catalog.py` fails once a `measured` entry of
`tests/bench/slo_catalog.toml` is past its `revalidate_by`. Without a notice that
failure comes by calendar date alone, on a commit that changed nothing. This prints one
warning per entry from 30 days before that date. In GitHub Actions the warnings are
annotations, and a table goes to the job summary.

Usage:
    python scripts/slo_expiry_notice.py

It never fails because of a date: the test above is the one place that does.
Standard library only.
"""

from __future__ import annotations

import datetime as dt
import os
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

CATALOG = Path(__file__).resolve().parents[1] / "tests" / "bench" / "slo_catalog.toml"
NOTICE_DAYS = 30


def ending_soon(
    entries: Iterable[Mapping[str, Any]], today: dt.date, days: int = NOTICE_DAYS
) -> list[tuple[str, dt.date, int]]:
    """``(id, last valid day, days left)`` of each measured entry to renew, soonest first.

    Days left is 0 on the last valid day and negative once the guard test fails.
    """
    due = [
        (entry["id"], entry["revalidate_by"], (entry["revalidate_by"] - today).days)
        for entry in entries
        if entry["status"] == "measured"
    ]
    return sorted((row for row in due if row[2] <= days), key=lambda row: (row[1], row[0]))


def _when(last: dt.date, left: int) -> str:
    if left < 0:
        return f"expired: was valid until {last}, and the SLO catalog test fails"
    return f"valid until {last} ({left} day(s) left), then the SLO catalog test fails"


def summary_markdown(due: list[tuple[str, dt.date, int]]) -> str:
    lines = [
        "### Measured SLO entries to renew",
        "",
        "Measure again and update `tests/bench/slo_catalog.toml`, or set `status = \"target\"`.",
        "",
        "| Entry | Valid until | Days left |",
        "|---|---|---:|",
    ]
    lines += [f"| `{eid}` | {last} | {left} |" for eid, last, left in due]
    return "\n".join([*lines, ""])


def main(today: dt.date | None = None, catalog: Path = CATALOG) -> int:
    entries = tomllib.loads(catalog.read_text(encoding="utf-8")).get("entry", [])
    due = ending_soon(entries, today or dt.date.today())
    if not due:
        print(f"no measured SLO entry ends within {NOTICE_DAYS} days")
        return 0
    prefix = "::warning title=SLO entry to renew::" if os.environ.get("GITHUB_ACTIONS") else ""
    for eid, last, left in due:
        print(f"{prefix}{eid}: {_when(last, left)}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(summary_markdown(due) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
