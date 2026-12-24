"""Submit-node half of ``offline-mlflow.sh``: verify, publish later, read back.

``listen DIR`` accepts connections on port 5000 while the job runs and writes one line
for each to ``DIR/connections``. ``publish DIR`` then does the rest, against a real
MLflow server that it starts on loopback after the job has ended.

A test fixture for the Slurm test bed, not a tool. Prints one PASS line for each step and
exits 1 at the first failure.
"""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

PORT = int(os.environ.get("TESTBED_TRACKING_PORT", "5000"))
LISTEN_LIMIT_S = 900
START_LIMIT_S = 180
#: What the job printed. It must not reach MLflow.
CONTENT = "OUTPUT-MUST-STAY-LOCAL"


def step(text: str) -> None:
    print(f"PASS: {text}", flush=True)


def expect(actual: object, wanted: object, what: str) -> None:
    if actual != wanted:
        print(f"FAIL: {what}: expected {wanted!r}, got {actual!r}", flush=True)
        raise SystemExit(1)


def listen(base: Path) -> None:
    """Write a line for each connection, until ``DIR/stop`` exists."""
    deadline = time.monotonic() + LISTEN_LIMIT_S
    with socket.create_server(("0.0.0.0", PORT)) as server:  # noqa: S104 -- the test bed's own network
        server.settimeout(0.5)
        with (base / "connections").open("w", buffering=1) as out:
            while time.monotonic() < deadline and not (base / "stop").exists():
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    continue
                connection.close()
                out.write("connection\n")
    (base / "stopped").touch()


def connections_during_the_job(base: Path) -> int:
    """How many the listener counted, after showing that it counts."""
    log = base / "connections"
    before = len(log.read_text().splitlines())
    socket.create_connection(("127.0.0.1", PORT), timeout=10).close()
    deadline = time.monotonic() + 10
    while len(log.read_text().splitlines()) != before + 1:
        expect(time.monotonic() < deadline, True, "the listener counts a connection")
        time.sleep(0.1)
    (base / "stop").touch()
    while not (base / "stopped").exists():  # the port is free again
        expect(time.monotonic() < deadline, True, "the listener stops")
        time.sleep(0.1)
    return before


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        data = path.read_bytes()
        digest.update(f"{path.relative_to(root)}\0{len(data)}\0".encode() + data)
    return digest.hexdigest()


def nova_verify(base: Path, capsule: Path) -> int:
    """The exit code of ``nova verify``, with a home that never saw the job's own log."""
    env = {**os.environ, "NOVAFABRIC_HOME": str(base / "seal")}
    command = [sys.executable, "-c", "from novafabric.cli.main import app; app()"]
    return subprocess.run(
        [*command, "verify", str(capsule)], env=env, capture_output=True, timeout=120
    ).returncode


def start_server(store: Path) -> subprocess.Popen[bytes]:
    with (store / "server.log").open("wb") as log:
        server = subprocess.Popen(
            [str(Path(sys.executable).with_name("mlflow")), "server",
             "--backend-store-uri", f"sqlite:///{store}/mlflow.db",
             "--artifacts-destination", str(store / "artifacts"),
             "--host", "127.0.0.1", "--port", str(PORT), "--workers", "1"],
            cwd=store, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
        )
    deadline = time.monotonic() + START_LIMIT_S
    while True:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2).close()
            return server
        except OSError:
            if server.poll() is not None or time.monotonic() > deadline:
                stop_server(server)
                print((store / "server.log").read_text(errors="replace")[-4000:])
                expect("not listening", "listening", "the MLflow server")
            time.sleep(0.5)


def stop_server(server: subprocess.Popen[bytes]) -> None:
    # Its workers are in its process group, not only the first process.
    for sig in (15, 9):
        try:
            os.killpg(server.pid, sig)
        except ProcessLookupError:
            break
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            continue
    server.wait(timeout=20)


def publish(base: Path) -> None:
    # Before MLflow is imported. A server that is down is answered at once, not in minutes.
    os.environ.update(
        MLFLOW_HTTP_REQUEST_MAX_RETRIES="0", MLFLOW_DISABLE_TELEMETRY="true", DO_NOT_TRACK="true"
    )
    import yaml  # noqa: PLC0415
    from mlflow.tracking import MlflowClient  # noqa: PLC0415

    from novafabric.interop.mlflow_sync import publish_run  # noqa: PLC0415

    expect(connections_during_the_job(base), 0, "connections to the tracking address by the job")
    step("the job made no connection to the tracking address it was given")

    tasks = {}
    for path in sorted((base / "tasks").iterdir()):
        node, job, array, task, code = path.read_text().split()
        tasks[task] = {"node": node, "job": job, "array": array, "code": code}
    expect({t: (v["node"], v["code"]) for t, v in tasks.items()},
           {"0": ("c1", "0"), "1": ("c1", "3")}, "node and exit code of each task")
    capsules: dict[str, Path] = {}
    for capsule in sorted(p for p in (base / "runs").iterdir() if p.is_dir()):
        manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
        slurm = manifest["host"]["slurm"]
        task = slurm["array_task_id"]
        capsules[task] = capsule
        expect((slurm["job_id"], slurm["array_job_id"]), (tasks[task]["job"], tasks[task]["array"]),
               f"Slurm ids of task {task}")
        wanted_status = "success" if task == "0" else "failure"
        expect(manifest["status"], wanted_status, f"status of task {task}")
        expect(CONTENT in (capsule / "outputs" / "stdout.txt").read_text(), True, "captured output")
    expect(sorted(capsules), ["0", "1"], "one capsule for each task")
    before = {task: tree_digest(capsule) for task, capsule in capsules.items()}
    step("one capsule for each array task, with its own Slurm ids and outcome")

    for task, capsule in capsules.items():
        expect(nova_verify(base, capsule), 0, f"nova verify, task {task}, before publishing")
    step("both capsules verify with no tracking server anywhere")

    address = f"http://127.0.0.1:{PORT}"

    def send(capsule: Path, experiment: str, **options: Any) -> Any:
        return publish_run(capsule, experiment_id=experiment, **options)

    preview = {t: send(c, "1") for t, c in capsules.items()}
    expect({r.status for r in preview.values()}, {"local_only"}, "with no destination")
    for task, receipt in preview.items():
        run_id = capsules[task].name
        wanted = {
            "novafabric.sync.record_id": run_id,
            "novafabric.capsule.run_id": run_id,
            "novafabric.capsule.digest": receipt.capsule_digest,
            "novafabric.slurm.job_id": tasks[task]["job"],
            "novafabric.slurm.array_job_id": tasks[task]["array"],
            "novafabric.slurm.array_task_id": task,
        }
        expect(receipt.tags, wanted, f"tags to publish, task {task}")
        expect(receipt.seal_status, "valid", f"seal, task {task}")
    down = send(capsules["0"], "1", tracking_uri=address, dry_run=False)
    expect(down.status, "run_unavailable", "with the server down")
    step("the preview lists identifiers only, and a server that is down changes nothing")

    with tempfile.TemporaryDirectory(prefix="offline-mlflow-") as folder:
        store = Path(folder)
        server = start_server(store)
        try:
            client = MlflowClient(tracking_uri=address)
            experiment = client.create_experiment("offline-slurm")
            to = {"tracking_uri": address, "dry_run": False}
            made = {t: send(c, experiment, **to) for t, c in capsules.items()}
            expect({r.status for r in made.values()}, {"published"}, "the first publish")
            again = {t: send(c, experiment, **to) for t, c in capsules.items()}
            expect({r.status for r in again.values()}, {"already_published"}, "the second publish")
            runs = list(client.search_runs([experiment], run_view_type=3))
            expect(len(runs), 2, "runs in MLflow after publishing twice")
            for task, receipt in made.items():
                run = client.get_run(receipt.mlflow_run_id)
                ours = {k: v for k, v in run.data.tags.items() if not k.startswith("mlflow.")}
                expect(ours, preview[task].tags, f"tags in MLflow, task {task}")
                expect((run.data.params, run.data.metrics), ({}, {}), "parameters and metrics")
                expect(run.info.status, "FINISHED", "status of the record")
        finally:
            stop_server(server)
        step("two runs in MLflow with the previewed tags; publishing again made none")
        stored = [p for p in store.rglob("*") if p.is_file()]
        expect(any(p.name == "mlflow.db" for p in stored), True, "the store was searched")
        for secret in (CONTENT, str(base)):
            hits = [p.name for p in stored if secret.encode() in p.read_bytes()]
            expect(hits, [], "files of the MLflow server with job output or paths")
    step("no output and no path of the job in MLflow's files")

    for task, capsule in capsules.items():
        expect(tree_digest(capsule), before[task], f"content of the capsule of task {task}")
        expect(nova_verify(base, capsule), 0, f"nova verify, task {task}, after publishing")
    step("both capsules are unchanged and verify with the server stopped")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("listen", "publish"):
        raise SystemExit("usage: offline_mlflow_check.py listen|publish DIR")
    {"listen": listen, "publish": publish}[sys.argv[1]](Path(sys.argv[2]))
