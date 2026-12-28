# Airflow DAG around `nova capture` (synthetic)

**Use this when you want to** see an Airflow 3 task keep a Run Capsule for an
agent-like script, on success and on failure, and gate a downstream task on it.

**Status: experimental.** The helper module has tests that need no Airflow. The
DAG was run on Airflow 3.4.1 on one machine, with `airflow standalone`.

| File | What it is |
|---|---|
| `agent.py` | The synthetic workload (standard library only) |
| `nova_task.py` | Runs a command under `nova capture`, then checks the capsule |
| `dag.py` | The DAG: `capture`, `validate`, `deliver`, once to succeed and once to fail |
| `requirements.txt` | The pinned Airflow version for the demo environment |

## Run it

Keep Airflow and NovaFabric in separate environments, so that neither one's
dependencies constrain the other. From this directory:

```bash
python3.12 -m venv /tmp/nova-venv && /tmp/nova-venv/bin/pip install novafabric
python3.12 -m venv /tmp/airflow-venv && /tmp/airflow-venv/bin/pip install -r requirements.txt \
  --constraint https://raw.githubusercontent.com/apache/airflow/constraints-3.4.1/constraints-3.12.txt

export AIRFLOW_HOME=/tmp/airflow-home
export AIRFLOW__CORE__DAGS_FOLDER="$PWD"
export AIRFLOW__CORE__LOAD_EXAMPLES=False
export NOVA_DEMO_NOVA=/tmp/nova-venv/bin/nova
export NOVA_DEMO_CAPSULE_ROOT=/tmp/airflow-capsules && mkdir -p "$NOVA_DEMO_CAPSULE_ROOT"

/tmp/airflow-venv/bin/airflow db migrate
/tmp/airflow-venv/bin/airflow dags test novafabric_synthetic_agent
```

`/tmp` is fine for a demo and wrong for real evidence: use storage that outlives
the worker.

Expected: the `success` chain succeeds. `capture_failure` fails with the agent's
exit status 3, `validate_failure` still passes because the failed run left a
valid capsule, and `deliver_failure` does not run. The DAG run is marked failed.

Without Airflow, the capsule can be checked wherever it is copied:

```bash
nova validate <capsule-directory>
```

## What fails open, and what fails closed

| Situation | `capture` task | `validate` task |
|---|---|---|
| Agent succeeds, capsule written | succeeds | `VALID` |
| Agent fails | fails with its exit status | `VALID` (the failure is recorded) |
| `nova` not found or cannot be started, or capsule root unusable | follows the agent, which runs uncaptured | `MISSING`, fails |
| The capsule directory cannot be read after the agent ran | follows the agent; no capsule is referenced | `MISSING`, fails |
| Capsule rejected, or not in this attempt's directory under the capsule root | already finished | `INVALID`, fails |
| `nova` not available to the check, or `NOVA_DEMO_CA_BUNDLE` set but empty | already finished | `UNAVAILABLE`, fails |

Set `NOVA_DEMO_REQUIRE_SEAL=1` to also require `nova verify`, and
`NOVA_DEMO_CA_BUNDLE` to say which signer you accept. Sealing must already be
configured on the worker (`nova seal init`).

## Limits

- `nova validate` checks structure. It does **not** detect edited content: that
  needs a sealed capsule and `nova verify`.
- The DAG id, run id and try number are what Airflow reported. Nothing signs them.
- The check accepts only a capsule in the directory made for this DAG run, this
  capture task and the try number in XCom. That directory is the only link: neither
  the capsule nor its seal names the task. Whoever can write to the capsule root can
  copy another capsule into it, and whoever can write the XCom value can name an
  earlier try of the same task.
- XCom carries the try number, the capsule path and statuses only. The command's
  output is not copied to the task log.
- A task that reaches its `execution_timeout` ends the agent and still leaves its
  capsule. A worker that is killed outright may leave none, or an incomplete one.
- One capsule describes one command. It says nothing about the rest of the DAG,
  and it is not a full replay of the agent.
- The XCom locator is a file path, so the validating worker must see the same
  storage as the capturing one.
