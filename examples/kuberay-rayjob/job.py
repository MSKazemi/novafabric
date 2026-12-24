"""The synthetic Ray job of the KubeRay example: no model, no key, no network, no user data.

Each decorated task or actor method writes one Run Capsule under ``<capsules>/runs``. The driver
creates the logical ids, so it knows which operations must be there; it writes them to
``<capsules>/expected.json`` for check_export.py.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from novafabric.adapters.ray_core import capture_task, child_invocation, new_invocation

CAPSULES = Path(os.environ.get("NOVA_RAYJOB_CAPSULES", "/capsules"))
RUNS = CAPSULES / "runs"
WORKER_NODES = 2
NODE_WAIT_S = 120


@capture_task("score", data_dir=RUNS)
def score(item: str) -> int:
    return len(item)


def fan_out(items: list[str], remote_score: Any) -> list[str]:
    """Nested tasks; returns the logical ids of the children."""
    import ray

    children = [child_invocation() for _ in items]
    refs = [remote_score.remote(i, nova_context=c) for i, c in zip(items, children, strict=True)]
    ray.get(refs)
    return [c.logical_id for c in children]


@capture_task("retried", data_dir=RUNS)
def retried(marker: str) -> str:
    """Fails once, so Ray runs it again: two attempts of one operation."""
    first = Path(marker)
    if not first.exists():
        first.touch()
        raise RuntimeError("the first attempt fails on purpose")
    return "ok"


class Counter:
    def __init__(self) -> None:
        self.n = 0

    @capture_task("count", data_dir=RUNS)
    def count(self) -> int:
        self.n += 1
        return self.n


def worker_nodes(ray: Any) -> list[str]:
    """The ids of the live nodes that take tasks, once all of them have joined."""
    deadline = time.monotonic() + NODE_WAIT_S
    while True:
        nodes = [n["NodeID"] for n in ray.nodes() if n["Alive"] and n["Resources"].get("CPU")]
        if len(nodes) >= WORKER_NODES:
            return sorted(nodes)
        if time.monotonic() > deadline:
            raise SystemExit(f"{len(nodes)} of {WORKER_NODES} worker nodes joined")
        time.sleep(1)


def main() -> None:
    import ray
    from ray.util.scheduling_strategies import NodeAffinitySchedulingStrategy

    ray.init()
    RUNS.mkdir(parents=True, exist_ok=True)
    operations: list[dict[str, Any]] = []

    def expect(name: str, logical_id: str, *statuses: str) -> None:
        operations.append({"name": name, "logical_id": logical_id, "statuses": sorted(statuses)})

    remote_score = ray.remote(score)
    nodes = worker_nodes(ray)
    for node in nodes:  # one task pinned to each worker pod
        context = new_invocation()
        here = remote_score.options(scheduling_strategy=NodeAffinitySchedulingStrategy(node, False))
        ray.get(here.remote("pinned", nova_context=context))
        expect("score", context.logical_id, "success")

    context = new_invocation()
    parent = ray.remote(capture_task("fan-out", data_dir=RUNS)(fan_out))
    children = ray.get(parent.remote(["a", "bb"], remote_score, nova_context=context))
    expect("fan-out", context.logical_id, "success")
    for child in children:
        expect("score", child, "success")

    context = new_invocation()
    again = ray.remote(max_retries=1, retry_exceptions=True)(retried)
    ray.get(again.remote(str(CAPSULES / "retried-once"), nova_context=context))
    expect("retried", context.logical_id, "failure", "success")

    counter = ray.remote(Counter).remote()
    for _ in range(2):
        context = new_invocation()
        ray.get(counter.count.remote(nova_context=context))
        expect("count", context.logical_id, "success")

    expected = {"ray": ray.__version__, "worker_nodes": nodes, "operations": operations}
    partial = CAPSULES / "expected.json.tmp"
    partial.write_text(json.dumps(expected, indent=1))
    partial.replace(CAPSULES / "expected.json")
    print(f"{len(operations)} operations done")


if __name__ == "__main__":
    main()
