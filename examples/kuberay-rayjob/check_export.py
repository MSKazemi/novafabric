"""Check the exported capsules of the KubeRay example offline, and say what was not covered.

    python check_export.py DIR      # DIR holds expected.json and runs/
    python check_export.py --list   # only the list of what is not covered

Needs NovaFabric, but no Ray, cluster, server or network. Exit status 0: every operation the
driver expected has its capsules, each one validates, and every worker pod wrote at least one.
The list of what is not covered is printed whatever the result is.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from novafabric import _bounded_yaml
from novafabric.cli.main import app
from novafabric.evidence.ray_attempts import EXTENSION_KEY, aggregate_ray_attempts

#: docs/integrations/kuberay-rayjob.md has the same list; a test compares the two.
NOT_COVERED = (
    "RayService, and Ray Serve requests on KubeRay",
    "Ray Train workers on KubeRay",
    "a worker pod that is evicted or scaled down during a task (`check_faults.py`: a deleted one)",
    "a head pod that restarts, and a RayJob that is retried (`backoffLimit`)",
    "an outage of a NovaFabric server or collector: the capsules are only files on a volume",
    "model calls inside a Ray task: the job makes none, so no wire hook is shown to record one",
    "sealing: the capsules are not sealed, and the check proves consistency, not origin",
    "several Kubernetes nodes, a ReadWriteMany volume and GPUs",
    "NetworkPolicy, TLS and token authentication of the Ray dashboard",
    "the cost of capture: nothing is measured",
)


def attempts_problems(export: Path, expected: dict[str, Any]) -> list[str]:
    runs = sorted(d for d in (export / "runs").iterdir() if d.is_dir())
    operations = expected["operations"]
    report = aggregate_ray_attempts(
        runs, expected_logical_ids=[o["logical_id"] for o in operations]
    )
    problems = []
    if report.completeness != "complete" or report.unexpected_logical_ids:
        problems.append(f"the set of attempts is not the expected one: {report.model_dump()}")
    found = {o.logical_id: sorted(a.status for a in o.attempts) for o in report.operations}
    for operation in operations:
        statuses = found.get(operation["logical_id"], [])
        if statuses != operation["statuses"]:
            problems.append(
                f"{operation['name']} {operation['logical_id']}: attempts {statuses}, "
                f"expected {operation['statuses']}"
            )
    return problems


def validate(capsule: Path) -> str | None:
    """What ``nova validate`` has against the capsule directory, if anything."""
    run = CliRunner().invoke(app, ["validate", str(capsule)])
    # A stream line that is no JSON is only a warning there; in a fresh export it is damage.
    if run.exit_code == 0 and "not valid JSON" not in run.output:
        return None
    return f"nova validate {capsule.name}: exit {run.exit_code}: {run.output.strip()[-300:]}"


def capsule_problems(export: Path, expected: dict[str, Any]) -> list[str]:
    manifests = sorted((export / "runs").glob("*/capsule.yaml"))
    problems = [p for p in (validate(m.parent) for m in manifests) if p is not None]
    wrote: set[str] = set()
    for manifest in manifests:
        facet = _bounded_yaml.safe_load(manifest.read_text())["extensions"][EXTENSION_KEY]
        wrote.add(facet["ray"].get("node_id", "unknown"))
    if wrote != set(expected["worker_nodes"]):
        problems.append(f"capsules came from {sorted(wrote)}, not from every worker pod")
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 2
    status = 0
    if argv[0] != "--list":
        export = Path(argv[0])
        try:
            expected = json.loads((export / "expected.json").read_text())
            problems = attempts_problems(export, expected) + capsule_problems(export, expected)
        except (OSError, ValueError, KeyError) as exc:
            problems = [f"the export cannot be read: {type(exc).__name__}: {exc}"]
        for problem in problems:
            print(f"FAIL: {problem}")
        if problems:
            status = 1
        else:
            attempts = sum(len(o["statuses"]) for o in expected["operations"])
            print(
                f"OK: {len(expected['operations'])} operations, {attempts} attempts, all valid; "
                f"written by {len(expected['worker_nodes'])} worker pods (Ray {expected['ray']})"
            )
    print("NOT COVERED by this check:")
    for item in NOT_COVERED:
        print(f"- {item}")
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
