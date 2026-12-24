"""Synthetic Airflow 3 DAG: capture an agent-like script, then gate on the capsule.

For each case there are three tasks::

    capture_<case> --> validate_<case> --> deliver_<case>
    capture_<case> ----------------------> deliver_<case>

``validate_<case>`` runs even when the capture task failed. ``deliver_<case>``
runs only when both succeeded. In the ``failure`` case the DAG run is therefore
reported as failed, which is the expected result.

Settings come from the worker's environment: ``NOVA_DEMO_CAPSULE_ROOT``
(an existing directory on storage that outlives the worker), and optionally
``NOVA_DEMO_NOVA``, ``NOVA_DEMO_PYTHON`` and ``NOVA_DEMO_REQUIRE_SEAL=1``.
"""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

import nova_task
from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, get_current_context, task

AGENT = str(Path(__file__).resolve().with_name("agent.py"))


@task
def capture_agent(agent_args: list[str]) -> None:
    ti = get_current_context()["ti"]
    attempt = nova_task.Attempt(ti.dag_id, ti.run_id, ti.task_id, ti.map_index, ti.try_number)
    outcome = nova_task.capture(
        [nova_task.agent_python(), AGENT, *agent_args],
        os.environ.get("NOVA_DEMO_CAPSULE_ROOT"),
        attempt,
    )
    # Pushed before raising, so a failed workload still leaves its reference.
    ti.xcom_push(key="evidence", value=outcome.reference(attempt))
    print(f"evidence={outcome.evidence} capsule={outcome.capsule_dir}")
    if outcome.exit_code != 0:
        raise RuntimeError(f"the agent exited with status {outcome.exit_code}")


@task(trigger_rule="all_done", retries=0)
def validate_capsule(capture_task_id: str) -> str:
    ti = get_current_context()["ti"]
    state = nova_task.check(
        ti.xcom_pull(task_ids=capture_task_id, key="evidence"),
        os.environ.get("NOVA_DEMO_CAPSULE_ROOT"),
        dag_id=ti.dag_id,
        dag_run_id=ti.run_id,
        task_id=capture_task_id,
        map_index=ti.map_index,
        require_seal=os.environ.get("NOVA_DEMO_REQUIRE_SEAL") == "1",
        ca_bundle=os.environ.get("NOVA_DEMO_CA_BUNDLE"),
    )
    if state != nova_task.VALID:
        raise RuntimeError(f"evidence gate: {state}")
    return state


with DAG(
    dag_id="novafabric_synthetic_agent",
    schedule=None,
    catchup=False,
    default_args={"execution_timeout": timedelta(minutes=5)},
    tags=["novafabric", "synthetic"],
) as dag:
    for case, agent_args in (("success", []), ("failure", ["--fail"])):
        captured = capture_agent.override(task_id=f"capture_{case}")(agent_args)
        checked = validate_capsule.override(task_id=f"validate_{case}")(f"capture_{case}")
        delivered = EmptyOperator(task_id=f"deliver_{case}")
        captured >> checked >> delivered
        captured >> delivered
