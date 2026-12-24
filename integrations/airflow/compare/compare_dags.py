"""The DAGs of ``run.py``: the same program in the same tasks, once per arm.

``plain`` is what a user gets without writing code for it. ``coded`` adds what a DAG author
can write with documented means only; the lines between the ``code`` markers are counted.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, get_current_context, task

ARM = os.environ["CMP_ARM"]
ROOT = Path(os.environ["CMP_ROOT"])
SAMPLES = int(os.environ["CMP_SAMPLES"])
COMMAND = [os.environ["CMP_PYTHON"], os.environ["CMP_WORKLOAD"]]
RETRY: dict[str, Any] = {
    # Long enough for run.py to repair the input between the two tries.
    "retries": 1, "retry_delay": timedelta(seconds=int(os.environ["CMP_RETRY_DELAY"])),
}
COST: dict[str, Any] = {"retries": 0, "max_active_tis_per_dag": 1}  # one at a time


def arguments(dag_id: str, name: str, index: int = -1) -> list[str]:
    folder = ROOT / dag_id
    late = "late.json" if name == "retry" else "stock.json"
    return [
        "--truth", str(folder / "truth.ndjson"), "--task", name, "--index", str(index),
        "--input", str(folder / late), "--out", str(folder / f"{name}.{index}.json"),
        *(["--shell"] if name == "shell" else []),
    ]


def plain() -> None:
    def line(dag_id: str, name: str, index: int = -1) -> str:
        return shlex.join([*COMMAND, *arguments(dag_id, name, index)])

    with DAG(dag_id := "incident_plain", schedule=None, catchup=False):
        BashOperator(task_id="retry", bash_command=line(dag_id, "retry"), **RETRY)
        BashOperator(task_id="shell", bash_command=line(dag_id, "shell"), retries=0)
        BashOperator.partial(task_id="mapped", retries=0).expand(
            bash_command=[line(dag_id, "mapped", i) for i in (0, 1)])
    with DAG(dag_id := "cost_plain", schedule=None, catchup=False):
        BashOperator.partial(task_id="cost", **COST).expand(
            bash_command=[line(dag_id, "cost", i) for i in range(SAMPLES)])


def _sha256(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def described(argv: list[str]) -> None:
    """Run the program and record what it read, wrote and returned, also when it failed."""
    source, target = (argv[argv.index(name) + 1] for name in ("--input", "--out"))
    # code: airflow
    before = _sha256(source)
    done = subprocess.run([*COMMAND, *argv], capture_output=True, text=True, check=False)
    print(done.stdout, done.stderr, sep="\n")
    after = _sha256(target)
    ti = get_current_context()["ti"]
    print("cmp-facts " + json.dumps({
        "try_number": ti.try_number, "exit_code": done.returncode,
        "input_sha256": before, "output_sha256": after}))
    # end
    if ARM == "openlineage":
        # code: openlineage
        from airflow.providers.openlineage.api import emit_dataset_lineage
        from openlineage.client.event_v2 import Dataset
        from openlineage.client.facet_v2 import dataset_version_dataset

        def dataset(path: str, version: str) -> Dataset:
            facet = dataset_version_dataset.DatasetVersionDatasetFacet(datasetVersion=version)
            return Dataset(namespace="file", name=path, facets={"version": facet})

        emit_dataset_lineage(
            inputs=[dataset(source, before)], outputs=[dataset(target, after)])
        # end
    # code: airflow
    if done.returncode:
        last = (done.stderr.strip().splitlines() or [""])[-1]
        raise RuntimeError(f"exit status {done.returncode}: {last}")
    # end


def coded() -> None:
    with DAG(dag_id := "incident_coded", schedule=None, catchup=False):
        task(task_id="retry", **RETRY)(described)(arguments(dag_id, "retry"))
        task(task_id="shell", retries=0)(described)(arguments(dag_id, "shell"))
        task(task_id="mapped", retries=0)(described).expand(
            argv=[arguments(dag_id, "mapped", i) for i in (0, 1)])
    with DAG(dag_id := "cost_coded", schedule=None, catchup=False):
        task(task_id="cost", **COST)(described).expand(
            argv=[arguments(dag_id, "cost", i) for i in range(SAMPLES)])


def captured() -> None:
    # code: novafabric
    from novafabric_airflow import NovaCaptureOperator

    capture: dict[str, Any] = {
        "command": COMMAND, "nova_executable": os.environ["CMP_NOVA"],
        "capsule_root": str(ROOT / "capsules"), "receipt_root": str(ROOT / "receipts")}
    # end
    with DAG(dag_id := "incident_captured", schedule=None, catchup=False):
        NovaCaptureOperator(
            task_id="retry", arguments=arguments(dag_id, "retry"), **capture, **RETRY)
        NovaCaptureOperator(
            task_id="shell", arguments=arguments(dag_id, "shell"), retries=0, **capture)
        NovaCaptureOperator.partial(task_id="mapped", retries=0, **capture).expand(
            arguments=[arguments(dag_id, "mapped", i) for i in (0, 1)])
    with DAG(dag_id := "cost_captured", schedule=None, catchup=False):
        NovaCaptureOperator.partial(task_id="cost", **capture, **COST).expand(
            arguments=[arguments(dag_id, "cost", i) for i in range(SAMPLES)])


if ARM == "novafabric":
    captured()
else:
    plain()
    coded()
