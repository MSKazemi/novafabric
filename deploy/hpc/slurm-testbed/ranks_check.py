"""Python half of ``ranks.sh``.

``measure DIR`` runs in each rank of a job step: it times a command that does nothing, plain and
under ``nova capture``, and writes the times to ``DIR/measured``. ``publish DIR`` runs on the
submit node after all jobs: it checks the capsules with no server running, starts a real MLflow
server on loopback, publishes twice, and prints the measured numbers. No time limit is checked.

A test fixture for the Slurm test bed, not a tool. Prints one PASS line for each step and
exits 1 at the first failure.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from offline_mlflow_check import (
    PORT,
    expect,
    nova_verify,
    start_server,
    step,
    stop_server,
    tree_digest,
)

ROUNDS = int(os.environ.get("TESTBED_ROUNDS", "8"))
NOTHING = ["/usr/bin/python3", "-c", "pass"]
#: Manifest fields that ``nova capture`` does not write, although the job set the variables.
NOT_RECORDED = ("rank", "world_size", "global_run_id", "parent_run_id", "distribution_role")


def seconds(command: list[str], env: dict[str, str]) -> float:
    start = time.perf_counter()
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=300)
    taken = time.perf_counter() - start
    expect(done.returncode, 0, f"exit code of {command[0]}: {done.stderr[-500:]}")
    return taken


def measure(base: Path) -> None:
    """One round to warm up, then pairs in changing order, so that drift hits both sides."""
    ranks, rank = os.environ["SLURM_NTASKS"], os.environ["SLURM_PROCID"]
    out = base / "measured" / f"capsules-{ranks}-{rank}"
    captured = [str(Path(sys.executable).with_name("nova")), "capture", "--output-dir", str(out),
                "--", *NOTHING]
    pairs = []
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "NOVAFABRIC_HOME": home, "NOVAFABRIC_SUGGEST": "0"}
        for number in range(ROUNDS + 1):
            pair = {}
            for name in ("plain", "captured") if number % 2 else ("captured", "plain"):
                pair[name] = seconds(NOTHING if name == "plain" else captured, env)
            pairs.append(pair)
    sizes = [sum(f.stat().st_size for f in c.rglob("*") if f.is_file())
             for c in out.iterdir() if c.is_dir()]
    expect(len(sizes), ROUNDS + 1, "capsules of the measurement")
    result = {"ranks": int(ranks), "pairs": pairs[1:], "bytes": sizes}
    (base / "measured" / f"{ranks}-{rank}.json").write_text(json.dumps(result))


def report(base: Path) -> None:
    for ranks in (1, 4):
        files = sorted((base / "measured").glob(f"{ranks}-*.json"))
        expect(len(files), ranks, f"results of the measurement with {ranks} at once")
        results = [json.loads(path.read_text()) for path in files]
        pairs = [pair for result in results for pair in result["pairs"]]
        added = [pair["captured"] - pair["plain"] for pair in pairs]
        print("MEASURED: " + json.dumps({
            "ranks_at_once": ranks, "pairs": len(pairs), "host_cpus": os.cpu_count(),
            "plain_median_s": round(statistics.median(p["plain"] for p in pairs), 3),
            "captured_median_s": round(statistics.median(p["captured"] for p in pairs), 3),
            "added_median_s": round(statistics.median(added), 3),
            "added_min_s": round(min(added), 3), "added_max_s": round(max(added), 3),
            "capsule_median_bytes": statistics.median(b for r in results for b in r["bytes"]),
        }), flush=True)


def nova_validate(capsule: Path) -> int:
    command = [sys.executable, "-c", "from novafabric.cli.main import app; app()"]
    return subprocess.run(
        [*command, "validate", str(capsule)], capture_output=True, timeout=120
    ).returncode


def folders(base: Path, kind: str) -> list[Path]:
    return sorted(p for p in (base / "runs" / kind).iterdir() if p.is_dir())


def publish(base: Path) -> None:
    # Before MLflow is imported.
    os.environ.update(MLFLOW_DISABLE_TELEMETRY="true", DO_NOT_TRACK="true")
    import yaml  # noqa: PLC0415
    from mlflow.tracking import MlflowClient  # noqa: PLC0415

    from novafabric.interop.mlflow_link import MlflowLinkError  # noqa: PLC0415
    from novafabric.interop.mlflow_sync import publish_run  # noqa: PLC0415

    jobs = {p.name: p.read_text().strip() for p in (base / "jobs").iterdir()}
    manifests: dict[Path, dict[str, Any]] = {}

    def read(capsule: Path, job: str) -> dict[str, Any]:
        manifest: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
        expect(manifest["host"]["slurm"]["job_id"], jobs[job], f"job id in {capsule.name}")
        manifests[capsule] = manifest
        return manifest

    seen, nodes = [], []
    for capsule in folders(base, "ranks"):
        manifest = read(capsule, "ranks")
        output = (capsule / "outputs" / "stdout.txt").read_text()
        line = re.fullmatch(r"rank (\d) attempt (\d) on (\S+)\s*", output)
        expect(line is not None, True, f"one line from one rank in {capsule.name}")
        assert line
        rank, attempt, node = line.groups()
        seen.append((attempt, rank))
        nodes.append((attempt, node))
        expect(manifest["status"], "success", f"status of rank {rank}, attempt {attempt}")
        expect(manifest["host"]["slurm"].get("restart_count"), None if attempt == "1" else 1,
               f"restart count of rank {rank}, attempt {attempt}")
        claimed = [name for name in NOT_RECORDED if manifest.get(name) is not None]
        expect(claimed, [], f"rank fields in the capsule of rank {rank}")
    expect(sorted(seen), [(a, r) for a in "12" for r in "0123"], "one capsule for each rank")
    expect(sorted(nodes), [(a, n) for a in "12" for n in ("c1", "c1", "c2", "c2")], "nodes")
    step("four ranks on two nodes left four capsules in each attempt; the second records a restart")
    step("no capsule says which rank it is: only the output that the ranks printed tells")

    (stopped,) = folders(base, "stopped")
    manifest = read(stopped, "stopped")
    expect(manifest["status"], "aborted", "status after SIGTERM")
    output = (stopped / "outputs" / "stdout.txt").read_text()
    expect(output.split(), ["HALF"], "output of the capture stopped with SIGTERM")
    step("a capture stopped with SIGTERM left a finished capsule that says aborted")

    (killed,) = folders(base, "killed")
    expect((base / "killed.code").read_text().strip(), "137", "exit code of the killed nova")
    expect((killed / "capsule.yaml").exists(), False, "a manifest after SIGKILL")
    expect(nova_validate(killed) != 0, True, "nova validate refuses the killed capture")
    expect(nova_verify(base, killed) != 0, True, "nova verify refuses the killed capture")
    step("a capture stopped with SIGKILL left no manifest, and validate and verify refuse it")

    capsules = list(manifests)
    with ThreadPoolExecutor(4) as pool:
        expect(set(pool.map(nova_validate, capsules)), {0}, "nova validate, no server running")
        expect(set(pool.map(lambda c: nova_verify(base, c), capsules)), {0},
               "nova verify, no server running")
    before = {capsule: tree_digest(capsule) for capsule in [*capsules, killed]}
    step(f"all {len(capsules)} finished capsules are valid and verify with no server running")

    def refused(**options: Any) -> None:
        try:
            receipt = publish_run(killed, **options)
        except MlflowLinkError:
            return
        expect(receipt.status, "refused", "publishing the killed capture")

    wanted = {}
    for capsule, manifest in manifests.items():
        receipt = publish_run(capsule, experiment_id="1")
        wanted[capsule] = {
            "novafabric.sync.record_id": capsule.name,
            "novafabric.capsule.run_id": capsule.name,
            "novafabric.capsule.digest": receipt.capsule_digest,
            "novafabric.slurm.job_id": manifest["host"]["slurm"]["job_id"],
        }
        if "restart_count" in manifest["host"]["slurm"]:
            wanted[capsule]["novafabric.slurm.restart_count"] = "1"
        expect(receipt.tags, wanted[capsule], f"tags to publish for {capsule.name}")

    with tempfile.TemporaryDirectory(prefix="ranks-mlflow-") as folder:
        server = start_server(Path(folder))
        try:
            address = f"http://127.0.0.1:{PORT}"
            client = MlflowClient(tracking_uri=address)
            to = {"experiment_id": client.create_experiment("slurm-ranks"),
                  "tracking_uri": address, "dry_run": False}
            took: dict[str, list[float]] = {}
            for status in ("published", "already_published"):
                for capsule in capsules:
                    start = time.perf_counter()
                    receipt = publish_run(capsule, **to)
                    took.setdefault(status, []).append(time.perf_counter() - start)
                    expect(receipt.status, status, f"publishing {capsule.name}")
                    run = client.get_run(receipt.mlflow_run_id)
                    ours = {k: v for k, v in run.data.tags.items() if not k.startswith("mlflow.")}
                    expect(ours, wanted[capsule], f"tags in MLflow for {capsule.name}")
            refused(**to)
            runs = list(client.search_runs([to["experiment_id"]], run_view_type=3))
            expect(len(runs), len(capsules), "runs in MLflow after publishing twice")
        finally:
            stop_server(server)
    step(f"{len(capsules)} runs in MLflow after publishing twice, and none for the killed capture")

    expect({c: tree_digest(c) for c in before}, before, "content of the capsules")
    step("publishing changed no capsule")
    report(base)
    print("MEASURED: " + json.dumps({
        "publish_median_s": round(statistics.median(took["published"]), 3),
        "publish_again_median_s": round(statistics.median(took["already_published"]), 3),
        "capsules": len(capsules),
    }), flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("measure", "publish"):
        raise SystemExit("usage: ranks_check.py measure|publish DIR")
    {"measure": measure, "publish": publish}[sys.argv[1]](Path(sys.argv[2]))
