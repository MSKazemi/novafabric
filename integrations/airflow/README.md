# novafabric-airflow

**Status: experimental.** Two Airflow 3 operators around the `nova` command line.
Not published to PyPI. Its tests run against a stand-in for the Task SDK: it has
**not yet been run on a real Airflow installation**.

## Install

From a checkout of the repository, into the Airflow worker's environment:

```bash
pip install ./integrations/airflow
```

This does not install NovaFabric. Install it in its own environment and pass
`nova_executable="/path/to/nova-venv/bin/nova"`, or use
`pip install './integrations/airflow[local]'` to share one environment.

## Use

```python
from airflow.sdk import DAG
from novafabric_airflow import NovaCaptureOperator, NovaVerifyOperator

with DAG("agent_with_evidence", schedule=None) as dag:
    run = NovaCaptureOperator(
        task_id="run_agent",
        command=["python", "/opt/agents/agent.py"],
        arguments=["--date", "{{ ds }}"],
        capsule_root="/mnt/capsules",
    )
    check = NovaVerifyOperator(
        task_id="check_evidence",
        capture_task_id="run_agent",
        capsule_root="/mnt/capsules",
    )
    run >> check
```

`capsule_root` must already exist, on storage that outlives the worker and that
the checking worker can read. `command` is not templated; `arguments` is.

## Behaviour

| Situation | `NovaCaptureOperator` | `NovaVerifyOperator` |
|---|---|---|
| Command succeeds, capsule written | succeeds | `VALID` |
| Command fails | raises `WorkloadFailedError` | not run, unless `trigger_rule="all_done"` |
| `nova` not found, or capsule root unusable | follows the command, run uncaptured | `MISSING` |
| Capsule rejected, or outside `capsule_root` | | `INVALID` |
| Reference from another run, task or map index | | `MISMATCH` |
| `nova` not available to the check | | `UNAVAILABLE` |

Every state except `VALID` raises `EvidenceGateError`.

With `trigger_rule="all_done"`, make later tasks depend on both operators
(`run >> check >> deliver` and `run >> deliver`). Otherwise a passing check can
hide the failed command.

`require_seal=True` also runs `nova verify`. Pass `ca_bundle` to say which signer
you accept; without it any signer passes. Sealing must already be configured on
the capturing worker (`nova seal init`).

## Limits

- Without `require_seal`, the check is structural and does **not** detect edited
  content.
- DAG, run, task and try identifiers are what Airflow reported. Nothing signs them.
- The command's output is not copied to the task log. XCom holds identifiers, the
  capsule path and statuses.
- A killed worker may leave no capsule, or an incomplete one.
- One capsule describes one command, not the whole DAG, and is not a full replay.
