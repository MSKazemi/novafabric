"""Measure what ``nova capture``, unsealed and sealed, adds to a run of the MLflow demo agent.

Three arms run the same program with the same interpreter: ``agent`` alone, ``captured``
under ``nova capture`` with no signing identity, and ``sealed`` under ``nova capture`` after
``nova seal init``. Two workloads: the demo agent (two tool calls) and a fixed synthetic
agent with many, so that start-up and per-call cost can be told apart. MLflow is left out:
publishing happens after the run.

    python scripts/bench_mlflow_demo_capture.py --out bench.json
    python scripts/bench_mlflow_demo_capture.py --repetitions 30 --wheel dist/nova.whl

The number of repetitions and the seed are fixed before the first run. Warm-up runs are
dropped. The arms of one workload are interleaved in a seeded random order, which is
recorded. Every sample is kept, and every failed run is listed with its reason: nothing is
retried and nothing is silently left out.

For each arm: wall time p50 and p95 (nearest rank) with a bootstrap 95 % interval, CPU
seconds of the process tree, the peak resident size of its largest single process (not the
sum of the tree) and the bytes of the capsule. No pass mark: one run describes one machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import threading
import time
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
DEMO_AGENT = REPO / "examples" / "mlflow-demo" / "agent.py"
ARMS = ("agent", "captured", "sealed")
WORKLOADS = ("demo", "many_calls")
_DROPPED = ("NOVA", "MLFLOW_", "OTEL_")
_TIMEOUT_S = 300
_BOOTSTRAP = 2000

#: The second workload: CALLS tool calls through the same recording interface.
MANY_CALLS_SOURCE = '''\
import os

from novafabric.capture import record


@record.tool(mutation_class="read-only", version="1")
def read_metric(index: int) -> int:
    return index


print(sum(read_metric(i) for i in range(int(os.environ["AGENT_CALLS"]))))
'''


def percentile(values: Sequence[float], percent: float) -> float:
    """Nearest rank: always one of the values."""
    return sorted(values)[max(0, math.ceil(percent / 100 * len(values)) - 1)]


def interval(values: Sequence[float], percent: float, seed: int) -> tuple[float, float]:
    """A bootstrap 95 % interval of :func:`percentile`, the same for the same seed."""
    rng = random.Random(seed)
    found = [
        percentile(rng.choices(values, k=len(values)), percent) for _ in range(_BOOTSTRAP)
    ]
    return percentile(found, 2.5), percentile(found, 97.5)


def schedule(repetitions: int, seed: int) -> list[tuple[str, str]]:
    """``(workload, arm)`` for every measured run: each arm *repetitions* times, shuffled."""
    rng = random.Random(seed)
    order: list[tuple[str, str]] = []
    for workload in WORKLOADS:
        block = [(workload, arm) for arm in ARMS for _ in range(repetitions)]
        rng.shuffle(block)
        order += block
    return order


def summarize(samples: Sequence[dict[str, Any]], seed: int) -> dict[str, Any]:
    """Per workload and arm. A failed run is counted and listed, and is in no number."""
    summary: dict[str, Any] = {}
    for workload in WORKLOADS:
        for arm in ARMS:
            mine = [s for s in samples if (s["workload"], s["arm"]) == (workload, arm)]
            if not mine:
                continue
            good = [s for s in mine if s["error"] is None]
            cell: dict[str, Any] = {
                "runs": len(mine),
                "failed": [s["error"] for s in mine if s["error"] is not None],
            }
            if good:
                wall = [s["wall_s"] for s in good]
                for name, percent in (("p50", 50.0), ("p95", 95.0)):
                    cell[f"wall_{name}_s"] = percentile(wall, percent)
                    cell[f"wall_{name}_interval_s"] = list(interval(wall, percent, seed))
                cell["cpu_p50_s"] = percentile([s["cpu_s"] for s in good], 50.0)
                cell["peak_rss_p50_kib"] = percentile([s["peak_rss_kib"] for s in good], 50.0)
                if arm != "agent":
                    cell["capsule_p50_bytes"] = percentile(
                        [s["capsule_bytes"] for s in good], 50.0
                    )
            summary.setdefault(workload, {})[arm] = cell
    return summary


def measure(argv: list[str], env: dict[str, str], cwd: Path) -> tuple[int, float, float, int]:
    """Run *argv*; return exit code, wall seconds, CPU seconds and peak RSS in KiB.

    CPU and RSS come from ``wait4``, so they cover the process and every child it waited for.
    """
    with (cwd / "output.txt").open("wb") as output:
        started = time.perf_counter()
        process = subprocess.Popen(argv, env=env, cwd=cwd, stdout=output, stderr=output)
        stop = threading.Timer(_TIMEOUT_S, process.kill)
        stop.start()
        try:
            _, status, usage = os.wait4(process.pid, 0)
        finally:
            stop.cancel()
        wall = time.perf_counter() - started
    process.returncode = os.waitstatus_to_exitcode(status)
    return process.returncode, wall, usage.ru_utime + usage.ru_stime, usage.ru_maxrss


def _nova() -> str:
    """The ``nova`` installed beside this interpreter, which also runs the control."""
    beside = Path(sysconfig.get_path("scripts")) / "nova"
    found = str(beside) if beside.is_file() else shutil.which("nova")
    if found is None:
        raise RuntimeError("`nova` not found beside this interpreter or on PATH")
    return found


def _environment(root: Path) -> dict[str, str]:
    """The caller's environment without NovaFabric, MLflow, OTel or proxies, homed in *root*."""
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(_DROPPED) and not name.upper().endswith("_PROXY")
    }
    for name in ("HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "NOVAFABRIC_HOME"):
        env[name] = str(root / name.lower())
        Path(env[name]).mkdir(parents=True)
    return env


def _capsule(runs: Path, arm: str, calls: int) -> tuple[int, str | None]:
    """The bytes of the one capsule of a run, or why the run does not count."""
    capsules = [path.parent for path in runs.glob("*/capsule.yaml")]
    if len(capsules) != 1:
        return 0, f"{len(capsules)} capsules, expected 1"
    capsule = capsules[0]
    if (capsule / ".seal").is_dir() != (arm == "sealed"):
        return 0, "sealed" if arm == "captured" else "not sealed"
    records = capsule / "tool-calls.jsonl"
    found = len(records.read_text(encoding="utf-8").splitlines()) if records.is_file() else 0
    if found != calls:
        return 0, f"{found} tool-call records, expected {calls}"
    return sum(p.stat().st_size for p in capsule.rglob("*") if p.is_file()), None


def _one(
    workload: str, arm: str, programs: dict[str, tuple[Path, int]],
    envs: dict[str, dict[str, str]], scratch: Path,
) -> dict[str, Any]:
    program, calls = programs[workload]
    cwd = Path(tempfile.mkdtemp(dir=scratch))
    env = {**envs[arm], "AGENT_CALLS": str(calls), "AGENT_MODE": "baseline"}
    argv = [sys.executable, str(program)]
    if arm != "agent":
        argv = [_nova(), "capture", "--output-dir", str(cwd / "runs"), "--", *argv]
    code, wall, cpu, rss = measure(argv, env, cwd)
    error = None if code == 0 else f"exit code {code}"
    size = 0
    if arm != "agent" and error is None:
        size, error = _capsule(cwd / "runs", arm, calls)
    shutil.rmtree(cwd, ignore_errors=True)
    return {
        "workload": workload, "arm": arm, "wall_s": wall, "cpu_s": cpu,
        "peak_rss_kib": rss, "capsule_bytes": size, "error": error,
    }


def _commit() -> str | None:
    done = subprocess.run(
        ["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    return done.stdout.strip() if done.returncode == 0 else None


def run(repetitions: int, warmup: int, calls: int, seed: int, scratch: Path) -> dict[str, Any]:
    """The whole measurement below *scratch*, which must be empty."""
    many = scratch / "many_calls.py"
    many.write_text(MANY_CALLS_SOURCE, encoding="utf-8")
    programs = {"demo": (DEMO_AGENT, 2), "many_calls": (many, calls)}
    envs = {arm: _environment(scratch / arm) for arm in ARMS}
    subprocess.run(
        [_nova(), "seal", "init"], env=envs["sealed"], cwd=scratch, check=True,
        capture_output=True, timeout=_TIMEOUT_S,
    )
    for workload in WORKLOADS:
        for arm in ARMS:
            for _ in range(warmup):
                _one(workload, arm, programs, envs, scratch)
    order = schedule(repetitions, seed)
    samples = [_one(workload, arm, programs, envs, scratch) for workload, arm in order]
    return {
        "machine": {"platform": platform.platform(), "cpus": os.cpu_count()},
        "versions": {
            "python": platform.python_version(),
            "novafabric": metadata.version("novafabric"),
        },
        "commit": _commit(),
        "repetitions": repetitions,
        "warmup": warmup,
        "many_calls": calls,
        "seed": seed,
        "order": [f"{workload}/{arm}" for workload, arm in order],
        "summary": summarize(samples, seed),
        "samples": samples,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repetitions", type=int, default=30, help="measured runs of each arm")
    parser.add_argument("--warmup", type=int, default=2, help="dropped runs of each arm")
    parser.add_argument("--calls", type=int, default=200, help="tool calls of the second workload")
    parser.add_argument("--seed", type=int, default=1, help="order of the runs and the intervals")
    parser.add_argument("--wheel", type=Path, help="the installed wheel, to record its digest")
    parser.add_argument("--out", type=Path, help="write the report here as well")
    args = parser.parse_args(argv)
    if args.repetitions < 1 or args.warmup < 0 or args.calls < 1:
        parser.error("--repetitions and --calls must be at least 1, --warmup at least 0")
    if not hasattr(os, "wait4"):
        parser.error("this measurement needs os.wait4 (Linux or macOS)")
    with tempfile.TemporaryDirectory() as scratch:
        report = run(args.repetitions, args.warmup, args.calls, args.seed, Path(scratch))
    report["wheel_sha256"] = (
        hashlib.sha256(args.wheel.read_bytes()).hexdigest() if args.wheel else None
    )
    text = json.dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    failed = sum(1 for sample in report["samples"] if sample["error"] is not None)
    if failed:
        sys.stderr.write(f"{failed} of {len(report['samples'])} runs failed; see the report\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
