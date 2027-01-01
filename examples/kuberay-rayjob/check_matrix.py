"""Check offline what the failure matrix of the KubeRay example left, and print what was seen.

    python check_matrix.py DIR   # DIR holds results.json, core/, serve/, evicted/, scaled-down/

Needs NovaFabric, but no Ray, cluster, server or network. Exit status 0: every Ray Core call is
accounted for, no cut stream is recorded as a success, and each interrupted task shows both of
its attempts. Ray Serve receipts are counted, not required: they can be dropped or lost.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

from check_export import validate
from check_faults import interrupted_call_problem, report_on

from novafabric import _bounded_yaml
from novafabric.adapters.ray_serve import EXTENSION_KEY, LOST_KEY


def percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile of a non-empty sample."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


def receipts(serve: Path) -> dict[str, list[dict[str, Any]]]:
    """The finished receipts, by the request id the client sent."""
    found: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(serve.glob("*/capsule.yaml")):
        manifest = _bounded_yaml.safe_load(path.read_text())
        facet = manifest["extensions"][EXTENSION_KEY]
        found.setdefault(facet["request_id"], []).append(
            {
                "run_id": path.parent.name,
                "status": manifest["status"],
                "reason": (manifest.get("metadata") or {}).get("partial_reason"),
                "scope": facet["outcome_scope"],
                "lost": facet[LOST_KEY],
            }
        )
    return found


def core_part(matrix: Path, core: dict[str, Any]) -> tuple[list[str], list[str]]:
    ids = core["logical_ids"]
    report = report_on(matrix / "core", ids)
    problems = []
    if report.completeness != "complete" or report.unexpected_logical_ids:
        problems.append(
            f"core: not every call has its capsule: missing {report.missing_logical_ids[:5]}, "
            f"unexpected {report.unexpected_logical_ids[:5]}, rejected {report.rejected[:5]}"
        )
    if core["present_at_return"] != len(ids):
        problems.append(
            f"core: {core['present_at_return']} of {len(ids)} capsules were there when the "
            f"results were back"
        )
    seen = [
        f"Ray Core: {len(ids)} tasks, {core['present_at_return']} capsules when the results "
        f"were back"
    ]
    return problems, seen


def serve_part(matrix: Path, serve: dict[str, Any]) -> tuple[list[str], list[str]]:
    by_id = receipts(matrix / "serve")
    saw = serve["client_saw"]
    problems: list[str] = []
    repeated = sorted(i for i, found in by_id.items() if len(found) > 1 and i != "after")
    if repeated:
        problems.append(f"serve: more than one receipt for one request: {repeated[:5]}")

    def outcome(request_id: str) -> list[tuple[str, str | None, str]]:
        return [(r["status"], r["reason"], r["scope"]) for r in by_id.get(request_id, [])]

    if saw["full"] != "complete" or outcome("full") != [("success", None, "stream_end")]:
        problems.append(f"serve: a stream read to its end: {saw['full']}, {outcome('full')}")
    if outcome("hangup") != [("partial", "cancelled", "stream_end")]:
        problems.append(f"serve: a stream the client left is recorded as {outcome('hangup')}")
    if saw["replica-cut"] == "complete":
        problems.append("serve: the deleted replica pod did not cut the stream")
    if any(status == "success" for status, _, _ in outcome("replica-cut")):
        problems.append(f"serve: a cut stream is recorded as a success: {outcome('replica-cut')}")

    seen = [
        f"stream read to its end: receipt {outcome('full')}",
        f"client left the stream: receipt {outcome('hangup')}",
        f"replica pod deleted during a stream: the client saw '{saw['replica-cut']}'; "
        + (f"receipt {outcome('replica-cut')}" if "replica-cut" in by_id else "no receipt"),
    ]
    lags = serve["written_after_ms"]
    for prefix, sent in serve["sent"].items():
        kept = [r for i, found in by_id.items() if i.startswith(f"{prefix}-") for r in found]
        late = [lags[r["run_id"]] for r in kept if r["run_id"] in lags]
        lag = (
            f"written p50 {percentile(late, 50)} ms, p95 {percentile(late, 95)} ms, "
            f"max {max(late)} ms after the request ended"
            if late
            else "no lag measured"
        )
        seen.append(f"{prefix}: {len(kept)} receipts of {sent} requests; {lag}")
    lost = max((r["lost"] for found in by_id.values() for r in found), default=0)
    seen.append(f"the largest {LOST_KEY} in a receipt: {lost}")
    return problems, seen


def check(matrix: Path) -> tuple[list[str], list[str]]:
    """What is wrong, and what was observed."""
    results = json.loads((matrix / "results.json").read_text())
    problems, seen = core_part(matrix, results["core"])
    more_problems, more_seen = serve_part(matrix, results["serve"])
    problems += more_problems
    seen += more_seen
    for name, asked in results["faults"].items():
        report = report_on(matrix / name, [asked["logical_id"]])
        problem, first = interrupted_call_problem(report, asked["logical_id"])
        if problem:
            problems.append(f"{name}: {problem}")
        seen.append(
            f"worker pod {name} during a task: Ray ran it again on {asked['ran_again_on']}; "
            f"the first attempt is {first} that names its call"
        )
    finished = sorted(matrix.glob("*/*/capsule.yaml"))
    problems += [p for m in finished if (p := validate(m.parent)) is not None]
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
    if not problems:
        print("OK: the failure matrix hides no loss of a Ray Core call")
    for line in seen:
        print(f"- {line}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
