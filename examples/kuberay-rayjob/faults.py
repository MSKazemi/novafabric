"""The failure cases of the KubeRay example: what is left of a capture that goes wrong.

Three captured tasks, each with one fault. Every one of them must still return its result:

* ``read-only``: the capsule store is a read-only mount;
* ``full``: the task fills the capsule store before it returns;
* ``killed``: the first attempt names its own pod and waits until somebody deletes that pod
  (scripts/kuberay_rayjob_smoke.sh does); Ray then runs the task again.

The driver writes the logical ids and the results to ``<faults>/expected.json`` for
check_faults.py.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import socket
import time
from pathlib import Path

from job import worker_nodes  # only the driver calls it, so no worker imports job.py

from novafabric.adapters.ray_core import capture_task, new_invocation

FAULTS = Path(os.environ.get("NOVA_RAYJOB_FAULTS", "/capsules/faults"))
RUNS = FAULTS / "runs"
#: The same directory as RUNS, through a read-only mount of the volume.
READ_ONLY = Path(os.environ.get("NOVA_RAYJOB_READ_ONLY", "/capsules-ro/faults/runs"))
#: A few MiB of memory in each worker pod. It is deleted with the pod.
SMALL = Path(os.environ.get("NOVA_RAYJOB_SMALL", "/small"))
POD_TO_DELETE = FAULTS / "pod-to-delete"
BALLAST = "ballast"
MAX_BALLAST = 64 * 1024 * 1024
KILL_WAIT_S = 300


def write_error(directory: Path) -> str:
    """The name of the error that a write to *directory* gives, or ``none``."""
    try:
        (directory / "probe").touch()
    except OSError as exc:
        return errno.errorcode.get(exc.errno or 0, "unknown")
    return "none"


def fill(store: Path) -> str:
    """Take all the space of *store*; the name of the error that ended it, or ``none``."""
    with (store / BALLAST).open("ab", buffering=0) as ballast:
        error = "none"
        for size, times in ((65536, MAX_BALLAST // 65536), (1, 65536)):
            try:
                for _ in range(times):
                    ballast.write(b"\0" * size)
            except OSError as exc:
                error = errno.errorcode.get(exc.errno or 0, "unknown")
        return error


@capture_task("read-only", data_dir=READ_ONLY)
def read_only() -> str:
    return write_error(READ_ONLY)


@capture_task("full", data_dir=SMALL / "runs")
def full() -> str:
    return fill(SMALL)


def keep_what_is_left() -> None:
    """Copy the small store to the volume. Not captured. The hidden lock files count too."""
    (SMALL / BALLAST).unlink()
    shutil.copytree(SMALL / "runs", FAULTS / "full")


@capture_task("killed", data_dir=RUNS)
def killed() -> str:
    """The name of the pod that ran the attempt that was not interrupted."""
    pod = socket.gethostname()
    if POD_TO_DELETE.exists():
        return pod
    partial = POD_TO_DELETE.with_suffix(".tmp")
    partial.write_text(pod)
    partial.replace(POD_TO_DELETE)
    time.sleep(KILL_WAIT_S)
    raise RuntimeError(f"nobody deleted this pod in {KILL_WAIT_S}s")  # Ray does not retry this


def main() -> None:
    import ray
    from ray.util.scheduling_strategies import NodeAffinitySchedulingStrategy

    ray.init()
    RUNS.mkdir(parents=True, exist_ok=True)
    here = NodeAffinitySchedulingStrategy(worker_nodes(ray)[0], False)
    operations = {}

    context = new_invocation()
    result = ray.get(ray.remote(read_only).remote(nova_context=context))
    operations["read-only"] = {"logical_id": context.logical_id, "result": result}

    context = new_invocation()
    result = ray.get(
        ray.remote(full).options(scheduling_strategy=here).remote(nova_context=context)
    )
    operations["full"] = {"logical_id": context.logical_id, "result": result}
    ray.get(ray.remote(keep_what_is_left).options(scheduling_strategy=here).remote())

    # Last: it costs a worker pod. ``max_retries`` is about a lost worker, not about an error.
    context = new_invocation()
    result = ray.get(ray.remote(max_retries=2)(killed).remote(nova_context=context))
    operations["killed"] = {"logical_id": context.logical_id, "result": result}

    partial = FAULTS / "expected.json.tmp"
    partial.write_text(json.dumps({"ray": ray.__version__, "operations": operations}, indent=1))
    partial.replace(FAULTS / "expected.json")
    print(f"{len(operations)} operations returned a result")


if __name__ == "__main__":
    main()
