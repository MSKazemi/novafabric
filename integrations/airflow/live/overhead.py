#!/usr/bin/env python3
"""Measure the time the operators of ``novafabric-airflow`` add to a command.

Run it with the Python of an environment that holds Airflow 3 and
``novafabric-airflow``, such as the one that ``check.py`` made. Each round times the same
command, which does nothing, in five ways:

- ``command``: started directly, as the reference;
- ``nova capture``: the ``nova`` command line around it;
- ``capture operator``: ``NovaCaptureOperator``, with a receipt and the archive flush;
- ``verify operator``: ``NovaVerifyOperator`` on the capsule of that round;
- ``verify + seal``: the same with ``require_seal`` and a CA bundle.

The operators are called directly, with a stand-in for the task instance: Airflow's own
scheduling, its database and the XCom request are not in the numbers. (Airflow warns that
``execute`` was called outside of its task runner.) The capture operator checks 20 times
a second whether the command has ended, so up to 50 ms of its time is waiting.

Standard library only; no network.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

ARMS = ("command", "nova capture", "capture operator", "verify operator", "verify + seal")


class _TaskInstance:
    """What the operators use of Airflow's task instance; XCom is a dictionary."""

    dag_id, run_id, map_index, try_number = "overhead", "manual", -1, 1

    def __init__(self, task_id: str, store: dict[str, Any]) -> None:
        self.task_id = task_id
        self.store = store

    def xcom_push(self, key: str, value: Any) -> None:
        self.store[key] = value

    def xcom_pull(self, task_ids: str, key: str, map_indexes: int) -> Any:
        return self.store.get(key)


def summary(samples: list[float]) -> dict[str, float]:
    """Median and 95th percentile (nearest rank) in milliseconds."""
    ordered = sorted(samples)
    rank = math.ceil(0.95 * len(ordered)) - 1
    return {"median_ms": round(1000 * statistics.median(ordered), 1),
            "p95_ms": round(1000 * ordered[rank], 1)}


def measure(
    nova: str, python: str, ca_bundle: str, work: Path, rounds: int, warmup: int = 1
) -> dict[str, Any]:
    """The times of *rounds* rounds, after *warmup* rounds that are not counted."""
    from novafabric_airflow import archive, operators

    command = [python, "-c", "pass"]
    capsules, receipts = work / "capsules", work / "receipts"
    for folder in (capsules, receipts):
        folder.mkdir()
    store: dict[str, Any] = {}
    archived = 0

    def direct() -> None:
        subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True)

    def cli() -> None:
        subprocess.run(
            [nova, "capture", "--output-dir", str(work / "cli"), "--", *command],
            stdin=subprocess.DEVNULL, capture_output=True, check=True)

    capture = operators.NovaCaptureOperator(
        task_id="capture", command=command, capsule_root=str(capsules),
        receipt_root=str(receipts), nova_executable=nova, durable_capsule_root=True)
    checks = [
        operators.NovaVerifyOperator(
            task_id=name, capture_task_id="capture", capsule_root=str(capsules),
            nova_executable=nova, **options)
        for name, options in (
            ("verify", {}), ("verify_seal", {"require_seal": True, "ca_bundle": ca_bundle}))
    ]

    def run(operator: Any) -> Callable[[], None]:
        return lambda: operator.execute({"ti": _TaskInstance(operator.task_id, store)})

    # The order within a group turns each round. A check needs the capsule of its round.
    groups = [[("command", direct), ("nova capture", cli), ("capture operator", run(capture))],
              [("verify operator", run(checks[0])), ("verify + seal", run(checks[1]))]]
    samples: dict[str, list[float]] = {arm: [] for arm in ARMS}
    for index in range(warmup + rounds):
        store.clear()
        for group in groups:
            turn = index % len(group)
            for arm, action in group[turn:] + group[:turn]:
                began = time.perf_counter()
                action()
                elapsed = time.perf_counter() - began
                if index >= warmup:
                    samples[arm].append(elapsed)
        reference = store[operators.XCOM_KEY]
        # A command that ran uncaptured would look like a very cheap capture. The checks
        # above have failed on it; this is for the receipt and the flush.
        if len(list(receipts.rglob("*.json"))) != index + 1:
            raise RuntimeError("the capture operator wrote no receipt")
        archived += index >= warmup and reference["archive"] == archive.ARCHIVED

    result = {arm: summary(samples[arm]) for arm in ARMS}
    for arm in ("nova capture", "capture operator"):
        added = [a - b for a, b in zip(samples[arm], samples["command"], strict=True)]
        result[arm]["added_median_ms"] = summary(added)["median_ms"]
    return {"rounds": rounds, "warmup_rounds": warmup, "archived_rounds": archived,
            "times": result, "samples_s": samples}


def _version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _field(path: str, name: str) -> str | None:
    """The value of the first ``name : value`` line of a file such as ``/proc/cpuinfo``."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return next((value.strip() for key, _, value in (line.partition(":") for line in lines)
                 if key.strip() == name), None)


def machine() -> dict[str, Any]:
    """What the times depend on; ``None`` where the system does not say."""
    try:  # on a cloud machine, its type
        product = Path("/sys/devices/virtual/dmi/id/product_name").read_text("utf-8").strip()
    except OSError:
        product = None
    return {
        "product": product, "cpu": _field("/proc/cpuinfo", "model name"),
        "architecture": platform.machine(), "cpu_count": os.cpu_count(),
        "memory": _field("/proc/meminfo", "MemTotal"), "platform": platform.platform(),
        "load_average_at_start": list(os.getloadavg()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--nova", required=True, type=Path, help="the nova executable to measure")
    parser.add_argument("--work", required=True, type=Path,
                        help="a new or empty folder; on a disk, not tmpfs")
    parser.add_argument("--rounds", type=int, default=20, help="counted rounds (default: 20)")
    parser.add_argument("--out", type=Path, help="also write the numbers to this file, as JSON")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be at least 1")
    work, nova = args.work.resolve(), str(args.nova.absolute())
    if not os.access(nova, os.X_OK):
        parser.error(f"{nova} is not an executable")
    if work.exists() and (not work.is_dir() or any(work.iterdir())):
        parser.error(f"{work} is not an empty folder")
    (work / "home").mkdir(parents=True)

    # Nothing of the caller's settings or keys may be used or changed.
    for name in list(os.environ):
        if name.startswith(("AIRFLOW", "NOVA", "PYTHON", "OPENLINEAGE", "XDG_")):
            del os.environ[name]
    os.environ.update({
        "HOME": str(work / "home"), "AIRFLOW_HOME": str(work / "airflow-home"),
        "AIRFLOW__CORE__LOAD_EXAMPLES": "False", "NOVAFABRIC_HOME": str(work / "nova-home"),
    })
    subprocess.run([nova, "seal", "init"], capture_output=True, check=True)
    ca = work / "nova-home" / "keys" / "novaseal" / "ca.crt.pem"
    where = machine()
    report = measure(nova, sys.executable, str(ca), work, args.rounds)
    nova_version = subprocess.run([nova, "--version"], capture_output=True, text=True, check=True)
    report["environment"] = {
        "nova": nova_version.stdout.strip(), "airflow": _version("apache-airflow"),
        "novafabric-airflow": _version("novafabric-airflow"),
        "python": platform.python_version(),
    }
    report["machine"] = where
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report["environment"]))
    print(json.dumps(where))
    print(f"{args.rounds} rounds, ms   {'median':>9} {'p95':>9} {'added':>9}")
    for arm, row in report["times"].items():
        print(f"{arm:<18} {row['median_ms']:>9} {row['p95_ms']:>9} "
              f"{row.get('added_median_ms', ''):>9}")
    if report["archived_rounds"] != args.rounds:
        print(f"only {report['archived_rounds']} of {args.rounds} capsules were ARCHIVED: "
              "the flush is not fully in the numbers; use a --work on a disk")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
