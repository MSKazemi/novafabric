#!/usr/bin/env python3
"""Ask Airflow, OpenLineage and NovaFabric the same questions after the same incident.

Run it on a throwaway machine: it installs a real Airflow and starts ``airflow standalone``,
open to anyone who can reach this machine's loopback. The network is needed for the
installation only. Synthetic data, no key, no model. ``README.md`` holds the method.

Writes ``result.json``, ``table.md`` and ``stores.tar.gz`` to the work folder. Exits 0 when
every round was measured, whoever does better, and 1 when one was not. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import resource
import shutil
import subprocess
import sys
import tarfile
import time
import traceback
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "live")]

import check  # noqa: E402
import score  # noqa: E402
from novafabric_airflow import evidence, receipts  # noqa: E402  (check.py sets the path)
from novafabric_airflow.versions import TESTED_AIRFLOW  # noqa: E402

ARMS = ("airflow", "openlineage", "novafabric")
#: The DAG variants of a deployment, and the name of the store in the result.
VARIANTS = {
    "airflow": {"plain": "airflow", "coded": "airflow+code"},
    "openlineage": {"plain": "openlineage", "coded": "openlineage+code"},
    "novafabric": {"captured": "novafabric"},
}
STORES = tuple(name for arm in ARMS for name in VARIANTS[arm].values())
BESIDE = tuple(f"{name} & airflow" for name in STORES if not name.startswith("airflow"))
#: What a user sets up beyond Airflow itself. README.md gives the source of each one.
OPENLINEAGE_POLICY = [{"scope": {}, "controls": {"include_full_task_info": True}}]
SETUP: dict[str, dict[str, list[str]]] = {
    "airflow": {"settings": [], "commands": []},
    "openlineage": {
        "settings": ["[openlineage] transport", "[openlineage] namespace",
                     "[openlineage] emission_policy"],
        "commands": ["pip install apache-airflow-providers-openlineage"]},
    "novafabric": {
        "settings": [],
        "commands": ["pip install novafabric (its own environment)",
                     "pip install ./integrations/airflow", "nova seal init"]},
}
SCHEMA = "novafabric.airflow-comparison/1"


def _size(folder: Path) -> int:
    return sum(p.lstat().st_size for p in folder.rglob("*") if p.is_file() and not p.is_symlink())


def install(work: Path, nova_wheel: str | None) -> dict[str, Any]:
    """Install step by step, so that each arm's own share is measured."""
    live = check.Live(work)
    steps: dict[str, Any] = {}

    def packages(python: str) -> dict[str, str]:
        listed = check._run([python, "-m", "pip", "list", "--format", "json"])
        return {p["name"]: p["version"] for p in json.loads(listed)}

    def measured(name: str, venv: str, action: Callable[[], None]) -> None:
        folder, python = work / venv, str(work / venv / "bin" / "python")
        if not folder.exists():
            check._run([sys.executable, "-m", "venv", str(folder)])
        before, had, began = _size(folder), packages(python), time.monotonic()
        action()
        seconds, has = time.monotonic() - began, packages(python)
        steps[name] = {
            "seconds": round(seconds, 1), "bytes": _size(folder) - before,
            "packages": len(has.keys() - had.keys())}

    def pip(python: str, *what: str) -> None:
        check._run([python, "-m", "pip", "install", "--quiet", *what])

    if nova_wheel is None:
        check._run([sys.executable, "-m", "venv", str(work / "build-venv")])
        check._run([str(work / "build-venv" / "bin" / "python"), "-m", "pip", "wheel", "--quiet",
                    "--no-deps", "--wheel-dir", str(work / "dist"), str(check.REPO)])
        (built,) = (work / "dist").glob("novafabric-*.whl")
        nova_wheel = str(built)
    source = work / "provider-source"  # a copy: building in the checkout would leave files
    shutil.copytree(HERE.parent, source, ignore=shutil.ignore_patterns("live", "compare"))
    pinned = ("--constraint", check.CONSTRAINTS)
    airflow, wheel = live.airflow_python, nova_wheel
    measured("airflow", "airflow-venv",
             lambda: pip(airflow, f"apache-airflow=={TESTED_AIRFLOW}", *pinned))
    measured("openlineage", "airflow-venv",
             lambda: pip(airflow, "apache-airflow-providers-openlineage", *pinned))
    measured("novafabric-provider", "airflow-venv", lambda: pip(airflow, str(source), *pinned))
    measured("novafabric", "nova-venv", lambda: pip(live.nova_python, wheel))
    versions = {**packages(airflow), **packages(live.nova_python)}
    return {"steps": steps, "versions": {
        name: versions.get(name) for name in (
            "apache-airflow", "apache-airflow-task-sdk", "apache-airflow-providers-openlineage",
            "openlineage-python", "novafabric", "novafabric-airflow")}}


class Deployment(check.Live):
    """One Airflow with one arm switched on, in a folder of its own."""

    def __init__(self, work: Path, folder: Path, arm: str, samples: int, delay: int) -> None:
        super().__init__(work)
        self.work, self.arm, self.samples = folder, arm, samples
        self.root = folder / "root"
        self.ca = str(folder / "nova-home" / "keys" / "novaseal" / "ca.crt.pem")
        self.env = self._environment()
        for name in [n for n in self.env if n.startswith("AIRFLOW__OPENLINEAGE__")]:
            if arm != "openlineage":
                del self.env[name]
        self.env.update({
            "CMP_ARM": arm, "CMP_ROOT": str(self.root), "CMP_SAMPLES": str(samples),
            "CMP_PYTHON": self.nova_python, "CMP_WORKLOAD": str(folder / "workload.py"),
            "CMP_NOVA": self.nova, "CMP_RETRY_DELAY": str(delay)})
        if arm == "openlineage":
            self.env["AIRFLOW__OPENLINEAGE__EMISSION_POLICY"] = json.dumps(OPENLINEAGE_POLICY)
        else:
            self.env["AIRFLOW__OPENLINEAGE__DISABLED"] = "True"

    def dags(self) -> list[tuple[str, str]]:
        return [(kind, f"{kind}_{v}") for kind in ("incident", "cost") for v in VARIANTS[self.arm]]

    def prepare(self) -> None:
        for name in ("home", "nova-home", "airflow-home", "dags", "root/capsules",
                     "root/receipts", "stores"):
            (self.work / name).mkdir(parents=True)
        shutil.copy(HERE / "compare_dags.py", self.work / "dags")
        shutil.copy(HERE / "workload.py", self.work)
        for _, dag_id in self.dags():
            (self.root / dag_id).mkdir()
            (self.root / dag_id / "stock.json").write_text('{"stock": 7}', encoding="utf-8")
            (self.root / dag_id / "late.json").write_text('{"note": "late"}', encoding="utf-8")
        if self.arm == "novafabric":
            check._run([self.nova, "seal", "init"], env=self.env)

    def drive(self) -> None:
        """The incidents together, then the cost runs one after the other."""
        def ended(names: list[str]) -> bool:
            return all(self.call("GET", self.runs[n])["state"] in ("success", "failed")
                       for n in names)

        incidents = [dag_id for kind, dag_id in self.dags() if kind == "incident"]
        for dag_id in incidents:
            self.trigger(dag_id, dag_id, "run-1", {})

        def failed_once(dag_id: str) -> bool:
            path = self.root / dag_id / "truth.ndjson"
            return path.is_file() and ("retry", -1, 1) in score.read_truth(path)

        for dag_id in incidents:
            check._until(partial(failed_once, dag_id), check.RUN_TIMEOUT_S,
                         f"try 1 of {dag_id}")
            late = self.root / dag_id / "late.json"
            repaired = late.with_suffix(".new")
            repaired.write_text('{"stock": 7, "note": "repaired"}', encoding="utf-8")
            os.replace(repaired, late)
        check._until(lambda: ended(incidents), check.RUN_TIMEOUT_S, "the incidents")
        for kind, dag_id in self.dags():
            if kind == "cost":
                self.trigger(dag_id, dag_id, "run-1", {})
                check._until(partial(ended, [dag_id]), 60 + 30 * self.samples, dag_id)
        if self.arm == "openlineage":
            self._until_lineage_is_written(incidents)

    def events(self, dag_id: str) -> list[str]:
        path = self.work / "openlineage.ndjson"
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        return [line for line in lines if line.strip()
                and json.loads(line)["job"]["name"].split(".")[0] == dag_id]

    def _until_lineage_is_written(self, dag_ids: list[str]) -> None:
        """The scheduler sends the last event of a DAG run later. A missing one is a result."""
        try:
            check._until(lambda: all(any("airflowState" in e for e in self.events(d))
                                     for d in dag_ids), 60, "the last lineage events")
        except TimeoutError as late:
            print(f"      note: {late}", flush=True)

    # -- what each arm stored ----------------------------------------------------

    def tries_of(self, dag_id: str) -> list[dict[str, Any]]:
        found = []
        for page in self.pages(dag_id):
            for ti in page["task_instances"]:
                index = "" if ti["map_index"] < 0 else f"/{ti['map_index']}"
                found += self.call("GET", f"{self.runs[dag_id]}/taskInstances/{ti['task_id']}"
                                          f"{index}/tries")["task_instances"]
        return found

    def _event_logs(self, dag_id: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        while True:
            page = self.call("GET", f"/api/v2/eventLogs?dag_id={dag_id}&limit=50"
                                    f"&offset={len(found)}")
            found += page["event_logs"]
            if not page["event_logs"] or len(found) >= page["total_entries"]:
                return found

    def export(self, dag_id: str) -> dict[str, Path]:
        """Copy each store of one incident, so that Airflow is not needed to read it."""
        stores = {"airflow": self.work / "stores" / dag_id / "airflow"}
        root = stores["airflow"]
        root.mkdir(parents=True)
        (root / "api.json").write_text(json.dumps(
            {"tries": self.tries_of(dag_id), "event_logs": self._event_logs(dag_id)}, indent=1),
            encoding="utf-8")
        logs = self.work / "airflow-home" / "logs" / f"dag_id={dag_id}" / "run_id=run-1"
        shutil.copytree(logs, root / "logs")
        if self.arm != "airflow":
            stores[self.arm] = own = self.work / "stores" / dag_id / self.arm
            own.mkdir()
        if self.arm == "openlineage":
            (own / "events.ndjson").write_text(
                "".join(f"{line}\n" for line in self.events(dag_id)), encoding="utf-8")
        elif self.arm == "novafabric":
            shutil.copy(self.ca, own / "ca.crt.pem")
            for path, receipt in score.receipts_of(self.root):
                if receipt["dag_id"] == dag_id:
                    target = own / path.relative_to(self.root)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy(path, target)
                    shutil.copytree(self.root / "capsules" / receipt["capsule_path"],
                                    own / "capsules" / receipt["capsule_path"])
        return stores

    # -- the cost -----------------------------------------------------------------

    def cost(self, variant: str) -> dict[str, Any]:
        dag_id = f"cost_{variant}"
        tries = self.tries_of(dag_id)
        if len(tries) != self.samples or any(t["state"] != "success" for t in tries):
            raise RuntimeError(f"{dag_id}: not every sample succeeded")
        logs = _size(self.work / "airflow-home" / "logs" / f"dag_id={dag_id}")
        own = 0
        if self.arm == "openlineage":
            own = sum(len(line.encode()) + 1 for line in self.events(dag_id))
        elif self.arm == "novafabric":
            for path, receipt in score.receipts_of(self.root):
                if receipt["dag_id"] == dag_id:
                    own += path.stat().st_size
                    own += _size(self.root / "capsules" / receipt["capsule_path"])
        return {"seconds": [t["duration"] for t in tries],
                "task_log_bytes": logs, "own_store_bytes": own, "attempts": len(tries)}


# -- processor time ------------------------------------------------------------------


def _cpu(argv: list[str], env: dict[str, str]) -> float:
    """User and system seconds of *argv* and of every process it started and waited for."""
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    done = subprocess.run(argv, env=env, capture_output=True, check=False, timeout=120)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(argv[:3])} ... exited {done.returncode}: "
                           f"{done.stderr[-500:]!r}")
    return round((after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime), 4)


def cpu_times(live: Deployment, folder: Path) -> dict[str, list[float]]:
    """Processor time of the program alone, under ``nova capture``, and of one offline check.

    Airflow's own processes are not in it: only the program and what NovaFabric adds to it.
    The two ways of running alternate, so that a drift of the machine reaches both.
    """
    folder.mkdir()
    (folder / "stock.json").write_text('{"stock": 7}', encoding="utf-8")
    program = [
        live.nova_python, str(HERE / "workload.py"), "--truth", str(folder / "truth.ndjson"),
        "--task", "cost", "--input", str(folder / "stock.json"), "--out", str(folder / "out.json")]
    found: dict[str, list[float]] = {"alone": [], "captured": [], "verify": []}
    for number in range(live.samples):
        found["alone"].append(_cpu(program, live.env))
        base = folder / f"capsules-{number}"
        found["captured"].append(_cpu(
            [live.nova, "capture", "--output-dir", str(base), "--", *program], live.env))
        (capsule,) = (p.parent for p in base.glob("*/capsule.yaml"))
        found["verify"].append(_cpu(
            [live.nova, "verify", "--ca-bundle", live.ca, str(capsule)], live.env))
    return found


# -- the question about later changes ------------------------------------------------


def _verdict(printed: str) -> bool | None:
    """``valid`` in the answer of ``nova verify --json``, or None if there is none."""
    try:
        answer = json.loads(printed)
    except ValueError:
        return None
    valid = answer.get("valid") if isinstance(answer, dict) else None
    return valid if isinstance(valid, bool) else None


class Verifier:
    """A third party: the files, the CA certificate and ``nova``. No key, log or server."""

    def __init__(self, live: Deployment, scratch: Path) -> None:
        self.live, self.scratch = live, scratch
        home = scratch / "third-party"
        home.mkdir()
        self.env = {**live.env, "HOME": str(home), "NOVAFABRIC_HOME": str(home / "nova")}
        self.seconds: list[float] = []

    def altered(self, root: Path) -> bool:
        found = score.receipts_of(root)
        if not found:
            raise RuntimeError("no receipt to check")
        changed = False
        tries: dict[tuple[str, int], list[receipts.Receipt]] = defaultdict(list)
        for path, raw in found:
            loaded = receipts.load(
                str(root / "receipts"), dag_id=raw["dag_id"], dag_run_id=raw["dag_run_id"],
                task_id=raw["task_id"], map_index=raw["map_index"])
            mine = [r for r in loaded.receipts if r.try_number == raw["try_number"]]
            tries[raw["task_id"], raw["map_index"]] += mine
            if len(mine) != 1 or receipts.check_receipt(
                    mine[0], str(root / "capsules")) != receipts.VERIFIED:
                changed = True
            began = time.monotonic()
            done = subprocess.run(
                [self.live.nova, "verify", "--json", "--ca-bundle", str(root / "ca.crt.pem"),
                 str(root / "capsules" / raw["capsule_path"])],
                env=self.env, capture_output=True, text=True, check=False, timeout=120)
            self.seconds.append(round(time.monotonic() - began, 3))
            valid = _verdict(done.stdout)
            # A crash exits 1 as well, but then there is no verdict.
            if valid is None or done.returncode != (0 if valid else 1):
                raise RuntimeError(f"nova verify of {path.name} exited {done.returncode} "
                                   f"without a matching verdict: {done.stderr[-500:]}")
            changed |= not valid
        # Added after the run of 2026-12-24, which took two swapped tries for unaltered.
        return changed or not all(
            receipts.tries_in_order(group, str(root / "capsules")) for group in tries.values())

    # Each change is made by someone who can write to the store and knows its format: the
    # receipts are written again by NovaFabric's own function, so that they fit.

    def _record(self, root: Path, attempt: score.Attempt, raw: dict[str, Any],
                capsule: Path) -> None:
        identity = evidence.Attempt(raw["dag_id"], raw["dag_run_id"], *attempt)
        receipts.record(identity, str(capsule), str(root / "capsules"), str(root / "receipts"))
        if not score._receipts_for(root, attempt):
            raise RuntimeError("the changed receipt was not written")

    def outcome(self, root: Path) -> None:
        ((path, raw),) = score._receipts_for(root, score.RETRY_1)
        score.falsify("novafabric", root, score.RETRY_1)
        path.unlink()
        self._record(root, score.RETRY_1, raw, root / "capsules" / raw["capsule_path"])

    def attribution(self, root: Path) -> None:
        ((one, first),) = score._receipts_for(root, score.RETRY_1)
        ((two, second),) = score._receipts_for(root, score.RETRY_2)
        one.unlink()
        two.unlink()
        self._record(root, score.RETRY_1, first, root / "capsules" / second["capsule_path"])
        self._record(root, score.RETRY_2, second, root / "capsules" / first["capsule_path"])

    def replaced(self, root: Path) -> None:
        """Another record of the same program, sealed with somebody else's key."""
        ((path, raw),) = score._receipts_for(root, score.RETRY_1)
        old = root / "capsules" / raw["capsule_path"]
        made = self.scratch / "forger"
        env = {**self.live.env, "HOME": str(made), "NOVAFABRIC_HOME": str(made / "nova")}
        made.mkdir()
        (made / "stock.json").write_text('{"stock": 7}', encoding="utf-8")
        check._run([self.live.nova, "seal", "init"], env=env)
        check._run([
            self.live.nova, "capture", "--output-dir", str(made / "capsules"), "--",
            self.live.nova_python, str(HERE / "workload.py"), "--truth", str(made / "truth"),
            "--task", "retry", "--input", str(made / "stock.json"),
            "--out", str(made / "out.json")], env=env)
        (capsule,) = (p.parent for p in (made / "capsules").glob("*/capsule.yaml"))
        path.unlink()
        shutil.rmtree(old)
        target = old.with_name(capsule.name)
        shutil.copytree(capsule, target)
        self._record(root, score.RETRY_1, raw, target)


CHANGES = (("untouched", None), ("outcome edited", "outcome"),
           ("tries swapped", "attribution"), ("replaced by another key's", "replaced"))


def ask_altered(store: str, label: str, root: Path, live: Deployment,
                scratch: Path) -> tuple[list[score.Cell], list[float]]:
    cells, seconds = [], []
    for case, change in CHANGES:
        answer: bool | None
        if store == "novafabric":
            place = scratch / f"altered-{change}"
            place.mkdir()
            verifier, copy = Verifier(live, place), place / "store"
            shutil.copytree(root, copy)
            if change is not None:
                getattr(verifier, change)(copy)
            answer = verifier.altered(copy)
            seconds += verifier.seconds
        else:
            answer = score.altered(store)
        truth = change is not None
        cells.append(score.Cell("altered later", case, label, score.score(answer, truth),
                                answer, truth))
    return cells, seconds


# -- one deployment ----------------------------------------------------------------------


def measure(live: Deployment) -> dict[str, Any]:
    """Run one arm once: answers, truth and cost."""
    live.prepare()
    began = time.monotonic()
    live.start(tuple(dag_id for _, dag_id in live.dags()))
    started = time.monotonic() - began
    live.drive()
    result: dict[str, Any] = {
        "arm": live.arm, "start_seconds": round(started, 1), "cells": [], "cost": {},
        "verify_seconds": [], "problems": []}
    exported = {}
    for variant, label in VARIANTS[live.arm].items():
        exported[label] = live.export(f"incident_{variant}")
        result["cost"][label] = live.cost(variant)
    live.stop()  # everything below needs no Airflow
    if live.arm == "novafabric":
        result["cpu"] = cpu_times(live, live.work / "cpu")
    result["airflow_database_bytes"] = sum(
        p.stat().st_size for p in (live.work / "airflow-home").glob("airflow.db*"))
    for variant, label in VARIANTS[live.arm].items():
        truth = score.read_truth(live.root / f"incident_{variant}" / "truth.ndjson")
        problems = score.preconditions(truth)
        if problems:
            result["problems"] += [f"{label}: {p}" for p in problems]
            continue
        scratch = live.work / "scratch" / variant
        scratch.mkdir(parents=True)
        stores = exported[label]
        beside = score.read_airflow(stores["airflow"])
        own = score.READERS[live.arm](stores[live.arm])
        cells = score.ask(label, own, truth)
        cells += score.ask_lost(label, live.arm, stores[live.arm], scratch)
        changes, seconds = ask_altered(live.arm, label, stores[live.arm], live, scratch)
        cells += changes
        result["verify_seconds"] += seconds
        if live.arm != "airflow":
            both = f"{label} & airflow"
            cells += score.ask(both, score.with_airflow(own, beside), truth)
            cells += score.ask_lost(both, live.arm, stores[live.arm], scratch, beside)
            cells += [score.Cell(c.question, c.case, both, c.result, c.answer, c.truth)
                      for c in changes]
        result["cells"] += [score.jsonable(c) for c in cells]
    return result


#: The rows of the processor-time table, as ``result.json`` names the measurements.
CPU_ROWS = (("alone", "the program alone"), ("captured", "the program under `nova capture`"),
            ("verify", "`nova verify` of one capsule"))


def _interval(values: list[float], name: str) -> dict[str, float | None]:
    low, high = score.median_interval(values) or (None, None)
    return {f"{name}_ci95_low": low, f"{name}_ci95_high": high}


def cpu_table(rounds: list[dict[str, Any]]) -> str:
    """Median and p95 processor seconds, the median with its 95 % interval. Empty if none."""
    found: dict[str, list[float]] = defaultdict(list)
    for r in rounds:
        for name, values in r.get("cpu", {}).items():
            found[name] += values
    if not found:
        return ""

    def text(value: float | None) -> str:
        return "none" if value is None else f"{value:.3f}"

    rows = ["| Processor time | samples | median s | 95 % interval | p95 s |",
            "|---|---|---|---|---|"]
    for name, label in CPU_ROWS:
        low, high = score.median_interval(found[name]) or (None, None)
        rows.append(f"| {label} | {len(found[name])} | {text(score.percentile(found[name], 50))} "
                    f"| {text(low)} to {text(high)} "
                    f"| {text(score.percentile(found[name], 95))} |")
    return "\n".join(rows) + "\n"


def summary(rounds: list[dict[str, Any]], installed: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The cost per store over all rounds, and the whole table."""
    cells = [score.Cell(**cell) for r in rounds for cell in r["cells"]]
    seconds: dict[str, list[float]] = defaultdict(list)
    own: dict[str, int] = defaultdict(int)
    logs: dict[str, int] = defaultdict(int)
    medians: dict[str, list[float]] = defaultdict(list)
    checks: dict[str, list[float]] = defaultdict(list)
    source = (HERE / "compare_dags.py").read_text(encoding="utf-8")
    for r in rounds:
        checks[r["arm"]] += r["verify_seconds"]
        for label, cost in r["cost"].items():
            seconds[label] += cost["seconds"]
            medians[label].append(score.percentile(cost["seconds"], 50) or 0.0)
            own[label] += cost["own_store_bytes"]
            logs[label] += cost["task_log_bytes"]
    steps = installed["steps"]
    costs: dict[str, Any] = {}
    for arm in ARMS:
        parts = {"airflow": [], "openlineage": ["openlineage"],
                 "novafabric": ["novafabric", "novafabric-provider"]}[arm]
        for variant, label in VARIANTS[arm].items():
            if not seconds[label]:
                continue
            count = len(seconds[label])
            lines = {"plain": 0, "captured": score.code_lines(source, "novafabric"),
                     "coded": score.code_lines(source, "airflow") + (
                         score.code_lines(source, "openlineage") if arm == "openlineage" else 0),
                     }[variant]
            costs[label] = {
                "samples": count, "task_p50_s": score.percentile(seconds[label], 50),
                **_interval(seconds[label], "task_p50_s"),
                "task_p95_s": score.percentile(seconds[label], 95),
                # How far the rounds differ: the interval above pools them.
                "task_p50_s_lowest_round": min(medians[label]),
                "task_p50_s_highest_round": max(medians[label]),
                "offline_checks": len(checks[arm]),
                "offline_check_p50_s": score.percentile(checks[arm], 50),
                **_interval(checks[arm], "offline_check_p50_s"),
                "own_bytes_per_attempt": round(own[label] / count),
                "task_log_bytes_per_attempt": round(logs[label] / count),
                "extra_packages": sum(steps[p]["packages"] for p in parts),
                "extra_install_bytes": sum(steps[p]["bytes"] for p in parts),
                "extra_install_s": round(sum(steps[p]["seconds"] for p in parts), 1),
                "settings": len(SETUP[arm]["settings"]), "commands": len(SETUP[arm]["commands"]),
                "dag_lines": lines}
    rows = ["| Cost | " + " | ".join(costs) + " |", "|---" * (len(costs) + 1) + "|"]
    if costs:
        rows += [f"| {key} | " + " | ".join(
            "none" if c[key] is None
            else f"{c[key]:.3f}" if "_p50_s" in key or "_p95_s" in key
            else str(c[key]) for c in costs.values())
            + " |" for key in next(iter(costs.values()))]
    parts = [score.table(cells, [*STORES, *BESIDE]), "\n".join(rows) + "\n", cpu_table(rounds)]
    return costs, "\n".join(part for part in parts if part)


def _source() -> dict[str, Any]:
    """The commit this runs from. With ``--nova-wheel`` it says nothing about the wheel."""
    def git(*what: str) -> str | None:
        try:
            done = subprocess.run(["git", "-C", str(check.REPO), *what],
                                  capture_output=True, text=True, check=False, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    changes = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": git("rev-parse", "HEAD"),
            "modified": None if changes is None else changes != ""}


def keep_stores(work: Path) -> Path:
    """``stores.tar.gz``: what every arm stored and what really happened, for a later check.

    The exported stores hold NovaFabric's CA certificate, and no key.
    """
    target = work / "stores.tar.gz"
    with tarfile.open(target, "w:gz") as archive:
        for path in sorted([*work.glob("round-*/stores"),
                            *work.glob("round-*/root/incident_*/truth.ndjson")]):
            archive.add(path, path.relative_to(work))
    return target


def _machine() -> dict[str, Any]:
    pages = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return {"system": platform.platform(), "machine": platform.machine(),
            "cpus": os.cpu_count(), "memory_bytes": pages, "python": platform.python_version()}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--work", type=Path, default=Path.home() / "nova-airflow-compare",
                        help="new or empty folder for everything this writes; not on tmpfs")
    parser.add_argument("--nova-wheel", help="wheel to test; default: built from this checkout")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--samples", type=int, default=10, help="cost samples per round and store")
    parser.add_argument("--retry-delay", type=int, default=20, help="seconds between the tries")
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error("Python 3.12 or later is needed")
    if min(args.rounds, args.samples, args.retry_delay) < 1:
        parser.error("--rounds, --samples and --retry-delay must be at least 1")
    work = args.work.resolve()
    if work.exists() and any(work.iterdir()):
        parser.error(f"{work} is not empty; choose another --work")
    work.mkdir(parents=True, exist_ok=True)

    source = _source()
    began = time.monotonic()
    print("... install", flush=True)
    installed = install(work, args.nova_wheel)
    rounds, problems = [], []
    for number in range(args.rounds):
        first = number % len(ARMS)
        for arm in ARMS[first:] + ARMS[:first]:  # no arm always runs on the freshest machine
            print(f"... round {number + 1}, {arm} ({time.monotonic() - began:.0f} s)", flush=True)
            live = Deployment(work, work / f"round-{number + 1}-{arm}", arm,
                              args.samples, args.retry_delay)
            try:
                rounds.append({"round": number + 1, **measure(live)})
                problems += [f"round {number + 1}, {p}" for p in rounds[-1]["problems"]]
            except Exception as exc:
                problems.append(f"round {number + 1}, {arm}: {type(exc).__name__}: {exc}")
                print(traceback.format_exc(), flush=True)
            finally:
                live.stop()
    costs, text = summary(rounds, installed)
    result = {
        "schema": SCHEMA, "complete": not problems, "problems": problems,
        "source": {**source, "nova_wheel": "given" if args.nova_wheel else "built here"},
        "machine": _machine(), "install": installed, "setup": SETUP,
        "parameters": {"rounds": args.rounds, "samples": args.samples,
                       "retry_delay_s": args.retry_delay},
        "costs": costs, "rounds": rounds}
    (work / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (work / "table.md").write_text(text, encoding="utf-8")
    keep_stores(work)
    print(text)
    print(f"{'INCOMPLETE' if problems else 'COMPLETE'}: {len(problems)} problems, "
          f"{time.monotonic() - began:.0f} s; result.json, table.md and stores.tar.gz are in "
          f"{work}")
    for problem in problems:
        print(f"  {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
