"""Check offline that the failure cases of the KubeRay example left no hidden gap.

    python check_faults.py DIR      # DIR holds expected.json, runs/ and full/

Needs NovaFabric, but no Ray, cluster, server or network. Exit status 0: every task returned its
result although its capture was cut or impossible, and the attempts report says ``partial`` and
names each loss. A capture that is complete here is a failure of the test.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from check_export import validate

from novafabric.evidence.ray_attempts import RayAttemptReport, aggregate_ray_attempts


def report_on(runs: Path, expected: list[str]) -> RayAttemptReport:
    directories = sorted(d for d in runs.iterdir() if d.is_dir())
    return aggregate_ray_attempts(directories, expected_logical_ids=expected)


def interrupted_call_problem(report: RayAttemptReport, logical_id: str) -> tuple[str | None, str]:
    """For one call whose first attempt was stopped: what is wrong, and what that attempt left."""
    finished = [a for o in report.operations for a in o.attempts]
    succeeded = [a for a in finished if a.status == "success"]
    # A worker that gets a SIGTERM first can still finish its capsule, as a failure.
    failed = [a for a in finished if a.status != "success"]
    cut = [r for r in report.rejected if r.reason == "incomplete_capture"]
    left = "an incomplete capsule" if cut else "a failure"
    if (
        {o.logical_id for o in report.operations} != {logical_id}
        or any(r.logical_id != logical_id for r in cut)
        or (len(succeeded), len(cut) + len(failed), len(report.rejected)) != (1, 1, len(cut))
        or report.conflicts
    ):
        dump = report.model_dump()
        return f"not one interrupted and one successful attempt of one call: {dump}", left
    return None, left


def check(faults: Path) -> tuple[list[str], list[str]]:
    """What is wrong, and what was observed."""
    operations: dict[str, Any] = json.loads((faults / "expected.json").read_text())["operations"]
    ids = {name: operation["logical_id"] for name, operation in operations.items()}
    results = {name: operation["result"] for name, operation in operations.items()}
    problems = [
        f"the {name} task saw {results[name]}, not {error}: the fault was not there"
        for name, error in (("read-only", "EROFS"), ("full", "ENOSPC"))
        if results[name] != error
    ]

    report = report_on(faults / "runs", list(ids.values()))
    dump = report.model_dump()
    if report.completeness != "partial":
        problems.append(f"the report hides the losses: {dump}")
    if report.missing_logical_ids != sorted([ids["read-only"], ids["full"]]):
        problems.append(f"the calls without a capsule are not the expected ones: {dump}")
    problem, first = interrupted_call_problem(report, ids["killed"])
    if problem:
        problems.append(problem)
    finished = [a for o in report.operations for a in o.attempts]
    problems += [p for a in finished if (p := validate(faults / "runs" / a.run_id)) is not None]

    left = report_on(faults / "full", [ids["full"]])
    if (
        left.operations
        or [r.reason for r in left.rejected] != ["incomplete_capture"]
        or left.rejected[0].logical_id != ids["full"]
    ):
        problems.append(
            f"the full store did not leave one incomplete capsule that names its call: "
            f"{left.model_dump()}"
        )

    pod = (faults / "pod-to-delete").read_text()
    seen = [
        "read-only store: the task returned; no capsule, only the expected list shows the call",
        "full store: the task returned; one incomplete capsule, which names its call",
        f"deleted worker pod {pod}: Ray ran the task again on {results['killed']}; the "
        f"first attempt is {first} that names its call",
    ]
    return problems, seen


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0].startswith("-"):
        print(__doc__)
        return 2
    try:
        problems, seen = check(Path(argv[0]))
    except (OSError, ValueError, KeyError) as exc:
        problems, seen = [f"the export cannot be read: {type(exc).__name__}: {exc}"], []
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print("OK: 3 faults, 3 results, no hidden loss (completeness: partial)")
    for line in seen:
        print(f"- {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
