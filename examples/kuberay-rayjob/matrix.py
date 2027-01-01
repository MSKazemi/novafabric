"""The failure matrix of the KubeRay example: what a capture leaves when the cluster changes.

Run by scripts/kuberay_rayjob_smoke.sh on a real cluster, after job.py and faults.py. In order:

* ``core``: many captured tasks; how many capsules are there the moment the results are back;
* ``serve``: a streamed answer read to its end, one the client hangs up on, and one whose
  replica pod the script deletes; then many requests, how many got a receipt and how late;
* ``evicted`` and ``scaled-down``: a task whose worker pod the script evicts through the
  Eviction API, and one whose pod KubeRay removes when the script lowers the replicas.

It writes what only the running cluster can see to ``<matrix>/results.json``; check_matrix.py
reads that and the capsules.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import socket
import time
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric.adapters.ray_core import capture_task, new_invocation
from novafabric.adapters.ray_serve import capture_request, flush

MATRIX = Path(os.environ.get("NOVA_RAYJOB_MATRIX_DIR", "/capsules/matrix"))
CORE_TASKS = 200
SEQUENTIAL = 200
BURST = 200
CONCURRENCY = 20
PORT = 8000
ROUTE = "/stream"
CHUNK_S = 0.1
FAULT_WAIT_S = 300
#: No new receipt for this long: the writer of the replica is done.
SETTLE_S = 5.0


def ask_for(fault: str, pod: str) -> None:
    """Ask the script to do *fault* to *pod*. The file is also the mark that it was asked."""
    partial = MATRIX / f"{fault}.tmp"
    partial.write_text(pod)
    partial.replace(MATRIX / f"{fault}.pod")


def sized(number: int) -> int:
    return number


def interrupted(fault: str) -> str:
    """The name of the pod that ran the attempt that was not interrupted."""
    pod = socket.gethostname()
    if (MATRIX / f"{fault}.pod").exists():
        return pod
    ask_for(fault, pod)
    time.sleep(FAULT_WAIT_S)
    raise RuntimeError(f"the pod was not {fault} in {FAULT_WAIT_S}s")  # Ray does not retry this


def core(ray: Any) -> dict[str, Any]:
    contexts = [new_invocation() for _ in range(CORE_TASKS)]
    task = ray.remote(capture_task("sized", data_dir=MATRIX / "core")(sized))
    ray.get([task.remote(n, nova_context=context) for n, context in enumerate(contexts)])
    # Counted before anything waits: a result that is back should have its capsule.
    present = len(list((MATRIX / "core").glob("*/capsule.yaml")))
    return {"logical_ids": [c.logical_id for c in contexts], "present_at_return": present}


def fault(ray: Any, name: str) -> dict[str, str]:
    context = new_invocation()
    task = capture_task(name, data_dir=MATRIX / name)(interrupted)
    result = ray.get(ray.remote(max_retries=2)(task).remote(name, nova_context=context))
    return {"logical_id": context.logical_id, "ran_again_on": result}


def _request_id(deployment: Any, request: Any) -> str | None:
    found: str | None = request.headers.get("x-request-id")
    return found


def application() -> Any:
    """One replica that streams its pod name and then as many chunks as the request asks for."""
    from ray import serve  # type: ignore[import-not-found,unused-ignore]
    from starlette.responses import StreamingResponse

    class Stream:
        @capture_request("matrix-stream", data_dir=MATRIX / "serve", request_id=_request_id)
        async def __call__(self, request: Any) -> Any:
            chunks = int(request.query_params.get("chunks", "0"))

            async def body() -> AsyncIterator[bytes]:
                yield f"{socket.gethostname()}\n".encode()
                for _ in range(chunks):
                    await asyncio.sleep(CHUNK_S)
                    yield b".\n"

            return StreamingResponse(body())

        def __del__(self) -> None:  # Ray Serve calls it before it stops a replica
            flush()

    return serve.deployment(num_replicas=1, ray_actor_options={"num_cpus": 0.5})(Stream).bind()


def open_stream(
    request_id: str, chunks: int
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=60)
    connection.request("GET", f"{ROUTE}?chunks={chunks}", headers={"X-Request-ID": request_id})
    return connection, connection.getresponse()


def ask(request_id: str) -> int:
    """The status of one short request read to its end, 0 when the connection failed."""
    try:
        connection, response = open_stream(request_id, 1)
        response.read()
        connection.close()
        return response.status
    except (OSError, http.client.HTTPException):
        return 0


def read_to_end() -> str:
    connection, response = open_stream("full", 5)
    lines = response.read().splitlines()
    connection.close()
    return "complete" if len(lines) == 6 else f"{len(lines)} lines"


def hang_up() -> str:
    connection, response = open_stream("hangup", 100)
    response.readline()
    response.close()
    connection.close()
    return "closed after the first line"


def cut_the_replica() -> str:
    """What the client saw of an answer whose replica pod was deleted while it streamed."""
    connection, response = open_stream("replica-cut", 600)
    ask_for("stream", response.readline().decode().strip())
    try:
        lines = response.read().splitlines()
    except (OSError, http.client.HTTPException) as exc:
        return f"broken: {type(exc).__name__}"
    finally:
        connection.close()
    return "complete" if len(lines) == 600 else f"ended early after {len(lines)} lines"


def settled(store: Path) -> None:
    deadline = time.monotonic() + 180
    count, since = -1, time.monotonic()
    while time.monotonic() - since < SETTLE_S and time.monotonic() < deadline:
        now = len(list(store.glob("*/capsule.yaml")))
        if now != count:
            count, since = now, time.monotonic()
        time.sleep(0.5)


def written_after(store: Path) -> dict[str, float]:
    """For each receipt, the milliseconds from the end of its request to its manifest on disk.

    Both times are of one clock only when the replica and the volume are on one machine.
    """
    lags = {}
    for manifest in store.glob("*/capsule.yaml"):
        finished = _bounded_yaml.safe_load(manifest.read_text())["finished_at"]
        end = datetime.strptime(finished, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        lags[manifest.parent.name] = round((manifest.stat().st_mtime - end.timestamp()) * 1000, 1)
    return lags


def serve_part() -> dict[str, Any]:
    from ray import serve

    serve.start(http_options={"host": "127.0.0.1", "port": PORT})
    serve.run(application(), name="matrix", route_prefix=ROUTE)
    saw = {"full": read_to_end(), "hangup": hang_up()}
    settled(MATRIX / "serve")
    codes = [ask(f"seq-{n}") for n in range(SEQUENTIAL)]
    settled(MATRIX / "serve")
    with ThreadPoolExecutor(CONCURRENCY) as pool:
        codes += list(pool.map(ask, (f"burst-{n}" for n in range(BURST))))
    settled(MATRIX / "serve")
    # Last: the replica dies with it, and with the receipts it had not written.
    saw["replica-cut"] = cut_the_replica()
    deadline = time.monotonic() + 180
    while ask("after") != 200:
        if time.monotonic() > deadline:
            raise SystemExit("no replica answers after the deleted pod")
        time.sleep(1)
    settled(MATRIX / "serve")
    serve.shutdown()
    return {
        "client_saw": saw,
        "sent": {"seq": SEQUENTIAL, "burst": BURST},
        "answered": codes.count(200),
        "written_after_ms": written_after(MATRIX / "serve"),
    }


def main() -> None:
    import ray
    from job import worker_nodes  # only the driver calls it, so no worker imports job.py

    ray.init()
    for name in ("core", "serve", "evicted", "scaled-down"):
        (MATRIX / name).mkdir(parents=True, exist_ok=True)
    worker_nodes(ray)
    results: dict[str, Any] = {"ray": ray.__version__, "core": core(ray), "serve": serve_part()}
    results["faults"] = {}
    for name in ("evicted", "scaled-down"):
        worker_nodes(ray)
        results["faults"][name] = fault(ray, name)

    partial = MATRIX / "results.json.tmp"
    partial.write_text(json.dumps(results, indent=1))
    partial.replace(MATRIX / "results.json")
    print("matrix done")


if __name__ == "__main__":
    main()
