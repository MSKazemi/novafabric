# novafabric-airflow

**Status: experimental.** Two Airflow 3 operators around the `nova` command line.
Not published to PyPI. Its tests run against a stand-in for the Task SDK; `live/check.py`
passed on Airflow 3.4.1, on one machine with `airflow standalone`. No other version,
executor or multi-machine set-up has been tried. What is tested, and by what, is in the
[security and claims matrix](MATRIX.md).

## Supported versions

| Airflow | Status | When the operators load |
|---|---|---|
| 3.4.x (Task SDK 1.4.x) | supported; only 3.4.1 has been run | nothing |
| newer | not tested | a warning in the log, and the operators are used anyway |
| 3.0 to 3.3 | not supported | refused: `pip` does not resolve it, and the import error names the version found |
| 2.x | not supported | refused: there is no Task SDK |

- A refusal is an import error of the DAG, so no task of it runs. After an Airflow
  upgrade the operators only warn, so that an untested version does not stop your work.
- If the Task SDK's version cannot be read, or its metadata names none, the operators warn
  as for a newer one.
- Python 3.12 or later, in a version that Airflow supports too. The
  [verified versions](#verified-versions) are listed below.
- Only the operators need Airflow. The receipts, the completeness gate, the
  OpenLineage correlation and the MLflow join run without it.

### Verified versions

*Status: experimental.* Each row is one full run of [`live/check.py`](live/check.py): the
NovaFabric wheel built from the checkout and installed into its own environment, made that day
for that Python, and the DAGs parsed and run by `airflow standalone` with `LocalExecutor`, on
one Linux x86-64 machine. NovaFabric 0.127.0 here is that build, not the published package.
The check writes the versions it installed to `versions.json`.

| Python | Airflow | Task SDK | Standard provider | OpenLineage provider | NovaFabric | MLflow | Live check | Date |
|---|---|---|---|---|---|---|---|---|
| 3.12.15 | 3.4.1 | 1.4.1 | 1.22.1 | 2.21.2 | 0.127.0 | 3.19.0 | 31 of 31 passed | 2026-12-29 |
| 3.13.15 | 3.4.1 | 1.4.1 | 1.22.1 | 2.21.2 | 0.127.0 | 3.19.0 | 31 of 31 passed | 2026-12-29 |
| 3.14.7 | 3.4.1 | 1.4.1 | 1.22.1 | 2.21.2 | 0.127.0 | 3.19.0 | 31 of 31 passed | 2026-12-29 |

The `novafabric-airflow` package was 0.1.0 in every run. A combination that is not listed
was not tried. What the package may touch, and the security and licence assessment, are in
[ASSESSMENT.md](ASSESSMENT.md).

## Install

From a checkout of the repository, into the Airflow worker's environment:

```bash
pip install ./integrations/airflow
```

This does not install NovaFabric. Install it in its own environment and pass
`nova_executable="/path/to/nova-venv/bin/nova"`, or use
`pip install './integrations/airflow[local]'` to share one environment.

Install it on every worker and wherever DAG files are parsed.

## Upgrade and remove

*No in-place upgrade under a running Airflow has been tried.*

- **The version number does not tell builds apart.** It is still 0.1.0, so note the commit
  you installed from.
- **Upgrade:** let running tasks finish, update the checkout, run the install command again in
  every environment that has the package with `--force-reinstall --no-deps` (the version number
  is the same, and `--no-deps` leaves Airflow as it is), then restart the workers and the DAG
  processor.
- **Readers first.** Receipts get new schema versions (see [Correlation
  receipts](#correlation-receipts)), and an older copy rejects a newer one. Upgrade whatever
  runs the gate, the lineage or the MLflow join before the capturing workers. For the same
  reason, going back to an older copy can reject receipts that are already written.
- **Read the [upgrade guide](../../docs/ops/upgrade-guide.md)** and the `CHANGELOG` for changes
  of behaviour. For example, a build from before `durable_capsule_root` called a capsule
  `ARCHIVED` without it, so a DAG with `require_archived=True` must now set it.
- **Upgrading Airflow** to an untested version gives a warning, not a failure (see above).
- **Remove:** take the two operators out of your DAGs first, or their import fails. Then
  `pip uninstall novafabric-airflow`. Capsules and receipts are plain files and stay.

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
        durable_capsule_root=True,  # you say /mnt/capsules outlives the worker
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
| Task killed, or `execution_timeout` reached | ends the command, records its capsule (status `aborted`), fails | not run, unless `trigger_rule="all_done"` |
| `nova` not found or cannot be started, or capsule root unusable | follows the command, run uncaptured | `MISSING` |
| `nova` starts but fails before the command | fails; the command does not run | `MISSING` |
| The capsule directory cannot be read after the command ran (stale mount, permissions, removed) | follows the command; no capsule is referenced, and the task log says why | `MISSING` |
| Capsule rejected, or not in this attempt's directory under `capsule_root` | | `INVALID` |
| Reference from another deployment, run, task or map index | | `MISMATCH` |
| Only one of the two operators names a `deployment` | | `UNKNOWN` |
| `nova` not available to the check | | `UNAVAILABLE` |

Every state except `VALID` raises `EvidenceGateError`.

With `trigger_rule="all_done"`, make later tasks depend on both operators
(`run >> check >> deliver` and `run >> deliver`). Otherwise a passing check can
hide the failed command.

A killed or timed-out task sends `nova` one SIGTERM. `nova` stops the command
(10 seconds, then SIGKILL) and writes the capsule; after 45 seconds the operator
gives up on it. Airflow itself kills the task after `[core]
killed_task_cleanup_time` (60 seconds by default), so do not set that lower.

`require_seal=True` also runs `nova verify`. Pass `ca_bundle` to say which signer
you accept; without it any signer passes.
An empty `ca_bundle` is refused. Sealing must already be configured on
the capturing worker (`nova seal init`).

## Archive state

*Status: experimental.* Besides the command's exit code, the XCom reference
carries `archive` (`ARCHIVED` or `UNKNOWN`) and `capsule_digest`, and
`NovaVerifyOperator` returns `archive`. The three are separate: a command can
fail and leave an `ARCHIVED` capsule, or succeed and leave `UNKNOWN` evidence.

- **At capture**, `ARCHIVED` means that `NovaCaptureOperator` has
  `durable_capsule_root=True`, every file and directory of the capsule was flushed
  to storage without an error and then read back to the digest, and `capsule_root`
  is not on `tmpfs`, `ramfs`, `overlay` (memory, or a container's own writable
  layer) or a Kubernetes `emptyDir`.
- **At the check**, it stays `ARCHIVED` only if the capsule the checking worker
  reads still has that digest.
- **The read-back asks storage, not memory.** Before both reads the operator asks
  Linux to drop its cached copy of the capsule's files (`posix_fadvise`). That is
  advice: a file system may still answer from a cache, and nothing is dropped
  on a system without the call.
- **Everything else is `UNKNOWN`:** a root not declared durable (the default),
  no reference (for example a killed worker), no capsule, `nova` ended by a signal, a storage error, a partial or changed
  capsule.
- **Not detected:** other storage that goes away with the worker, such as a cloud
  instance disk, a `hostPath` or a generic ephemeral volume, and any of this on a
  worker that is not Linux. This is why you have to declare the root: the package
  believes `durable_capsule_root=True` and cannot prove it.

An `emptyDir` is recognised by the kubelet's directory name in `/proc/self/mountinfo`.
That was checked with made mount tables and a bind mount of a directory of that name,
not in a Kubernetes cluster. A sandboxed runtime such as Kata Containers or gVisor may
not show that name.

An instance disk looks like any other disk from inside. To require shared storage,
list the file system types that you accept, spelled as
`findmnt -no FSTYPE -T /mnt/capsules` prints them on the worker:

```python
NovaCaptureOperator(..., capsule_root="/mnt/capsules", durable_capsule_root=True,
                    archive_file_systems=["nfs4", "ceph"])
```

Then a capsule on any other type, or where the type cannot be read, is `UNKNOWN`.
The list does not fail the task and does not make a volatile type or an `emptyDir`
count. A block-device volume, such as a cloud persistent disk, has the same type as
an instance disk (for example `ext4`), so a list cannot tell them apart.

With `require_archived=True`, `NovaVerifyOperator` also fails on `UNKNOWN`. The
default is `False`, and then a `VALID` capsule passes whatever its archive state.

`ARCHIVED` is not a replica, a backup or a retention guarantee, and a read may
still be answered from a cache. The digest comes through XCom unsigned. Nothing
uploads the capsule: it stays under `capsule_root`.

## Correlation receipts

*Status: experimental.* Pass `receipt_root="/mnt/receipts"` to
`NovaCaptureOperator` to also write, for each capsule, a small JSON file outside
the capsule: the task attempt, the capsule run id, its path under `capsule_root`
and its digest. `receipt_root` must already exist, on a file system with hard
links. A receipt that cannot be written is logged and the task goes on.

```python
from novafabric_airflow import receipts

found = receipts.load("/mnt/receipts", dag_id="agent_with_evidence",
                      dag_run_id=run_id, task_id="run_agent", map_index=-1)
for receipt in found.receipts:
    state = receipts.check_receipt(receipt, "/mnt/capsules")
```

- **Source trust.** A receipt is unsigned. The task identity and the digest in it
  are `self-reported`. `check_receipt` returns `verified` only when the capsule on
  disk has that digest, `mismatch` when it does not, and `unavailable` when it
  cannot be read. `verified` is not a seal or signer check, and it never applies
  to the task identity: whoever can write the store can forge a receipt.
- **Duplicates** of the same attempt and capsule leave the first file unchanged.
- **Order.** Receipts are listed by try number, whatever order they arrived in.
  Two capsules for one try are both kept and named in `conflicting_tries`.
- **Rejected files.** `rejected` counts malformed or misfiled files anywhere in
  the store, and receipts with an identifier, path or time longer than one that
  `record` writes. A receipt that was removed is not detected.
- **Format.** New receipts have schema version 0.2.0, which adds the optional
  `deployment`. Receipts of version 0.1.0 are still read. An older copy of this
  package rejects 0.2.0, so update the readers first.
- **Task loops (Airflow 3.4).** The receipt of a task in a loop has a `loop` part with the
  `region_id`, `trajectory` and `iteration` that Airflow gives as `ti.loop`, and schema version
  0.3.0, which an older copy of this package rejects. The `loop` part is also in the XCom reference
  and in the capsule's directory name. Outside a loop nothing changes. A position that cannot be
  read never fails the task: it is left out of the receipt, with a warning in the task log, and the
  XCom reference says `"loop": "unreadable"`, which `NovaVerifyOperator` never accepts. `load`, the
  OpenLineage correlation and the MLflow join keep iterations apart: the same try number in two
  iterations is not a conflict, and each row names its `iteration` and `trajectory`. A receipt
  without a loop position beside receipts of iterations, for the same try, could be any of them, so
  that try is in conflict everywhere. For a gate over a whole DAG run, see the section after the
  next.

## Several Airflow deployments

*Status: experimental.* Two deployments can have the same DAG, run and task ids.
If they share a `capsule_root` or `receipt_root`, name each one, in both operators
and in every reader:

```python
NovaCaptureOperator(..., deployment="prod-eu")
NovaVerifyOperator(..., deployment="prod-eu")
receipts.load(..., deployment="prod-eu")   # also evaluate, correlate and join
```

- The name goes into the XCom reference, the receipt, the capsule's directory name
  and the OpenLineage facet. It is self-reported and unsigned, and it separates
  evidence by mistake, not by attack: whoever can write the store can use any name.
- **No name means unknown, never equal.** If only one side names a deployment, the
  check gives `UNKNOWN`, `load` lists the receipt in `unknown_deployment` and not in
  `receipts`, and the gate, the lineage and the MLflow join give `UNKNOWN`.
- Without any name nothing changes: paths and answers stay as they were, and two
  unnamed deployments in one store cannot be told apart.
- Start naming between DAG runs: tries of one task instance from before and after
  the change are not counted together.

## DAG run completeness gate

*Status: experimental.* `completeness.evaluate` asks whether a finished DAG run
left every capsule it should have. It needs no Airflow and changes nothing. You
supply the expected set and what the scheduler reports; it reads the receipts and
capsules, and `require_pass` raises in the one downstream step you want to block.
Capture itself still never fails a task for an evidence problem.

```python
from novafabric_airflow import completeness

policy = completeness.Policy(
    expected=frozenset({("plan", -1), ("work", 0), ("work", 1)}),
    may_skip=frozenset(),                      # task ids
    not_captured=frozenset({"evidence_gate"}),
    ca_bundle="/etc/nova/signer.pem",
)
# The decoded pages of GET /api/v2/dags/{dag_id}/dagRuns/{run_id}/taskInstances
states = completeness.task_states(pages, dag_id=dag_id, dag_run_id=run_id)
report = completeness.evaluate(policy, states, "/mnt/capsules", "/mnt/receipts",
                               dag_id=dag_id, dag_run_id=run_id)
completeness.require_pass(report)
```

You make the requests, with your own credentials and `limit`/`offset` paging.
`task_states` returns `None` if the pages are malformed, about another run or do not
add up to `total_entries`. `None`, also what to pass when the scheduler cannot be
reached, gives `UNKNOWN`.

`PASS` needs, for every expected instance, exactly one receipt and one unchanged,
readable, accepted capsule for **each try** up to the reported one. `nova
validate` always runs; `nova verify` runs too unless `require_seal=False`.

| Verdict | Reasons in `report.findings` |
|---|---|
| `FAIL` | `missing_capsule`, `capsule_unavailable` (gone or unreadable), `capsule_changed`, `capsule_invalid` (rejected by `nova`, including a bad signature, or not in that try's directory under the capsule root), `conflicting_capsules`, `shared_capsule`, `unexpected_instance`, `unexpected_try`, `not_reported`, `reported_twice`, `removed`, `never_ran`, `no_attempt` (finished without a try, for example marked by hand), `skipped_not_allowed` |
| `UNKNOWN` | `scheduler_unavailable`, `receipt_store_unavailable`, `unreadable_receipt`, `deployment_unknown`, `check_unavailable` (no `nova`, or it timed out), `not_finished`, `try_number_out_of_range` (over 1000), `capsule_limit_reached`, `may_have_reattached`, `tries_out_of_order`, `loop_unknown`, `loop_region_unknown`, `loop_rerun` and `iterations_out_of_order` (see below) |

- **`PASS` is about evidence, not success.** A failed task with its capsule is
  complete. Use Airflow trigger rules for task success.
- **Any unreadable receipt in the store** gives `UNKNOWN`, also for other DAG
  runs, because it cannot be told whose it is. The finding's `detail`, also in the message of
  `require_pass`, names up to three such files and says that they may belong to another DAG run,
  deployment or owner. So in a shared store one owner's broken file holds up everybody's gate:
  give owners who do not trust each other a store each.
- **At most 10,000 capsules are checked in one call**, because each one is hashed and costs up to
  two `nova` runs of at most 120 seconds. If the DAG run has more, the finding
  `capsule_limit_reached` says how many were left, and the verdict is not `PASS`. Missing capsules are
  still found for all of them. Set another limit with `evaluate(..., max_capsules=...)`.
- `report.to_dict()` holds identifiers, digests and reasons, no capsule content. It also
  lists the policy's exceptions, `may_skip`, `not_captured` and `may_reattach`. It has at most 500
  findings, failures first, and 500 capsules; `findings_omitted` and `evidence_omitted` count the
  rest. The verdict is about all of them, and `report.findings` and `report.evidence` hold them.
- **A retry can reconnect to the job of an earlier try**, as `KubernetesPodOperator` does
  with a pod that still runs. If you capture inside the pod and write the receipt yourself,
  one capsule then covers two tries, and the other try is `missing_capsule`. Name such
  tasks in `may_reattach`: if another try of the same task instance has an accepted capsule, the try
  without one is `may_have_reattached` and the verdict `UNKNOWN`. It is never `PASS`, because the
  gate cannot tell this from a lost capsule. Checked with made receipts, not with a real pod.
  The operators in this package do not reconnect.
- **Exchanged tries.** A sealed capsule does not name its try, but it holds its start time. If a
  later try's capsule did not start later than an earlier one's, or a start cannot be read, the
  task instance is `tries_out_of_order` and the verdict `UNKNOWN`: the capsules were exchanged,
  or the clock of a worker is wrong. A capsule of another task or map index is not noticed this
  way. `receipts.tries_in_order` answers the same question for receipts you loaded yourself; a
  capsule outside the capsule root is not read and counts as a start that cannot be read.
- **Source trust.** The expected set and task states are only as good as where you
  got them. Receipts are unsigned, and a seal does not name the task: without
  `ca_bundle` a self-made key passes. A forged receipt cannot claim a capsule where
  another run or try left it, but whoever can write the capsule root can copy a
  signed capsule into this try's directory. A removed receipt of an unexpected child that the
  scheduler does not report is not detected.
- **Task loops (Airflow 3.4).** Every iteration that the scheduler reports needs its own
  capsules, one for each try. Name the task once in `expected`; that covers all its iterations, and
  findings and references name the `iteration`. `task_states` reads it from `loop_iteration` of the
  REST answer. A mapped task in a loop can have another number of map indexes in each iteration: name
  every index you accept, and one that no iteration has is `not_reported`. How many iterations a loop
  should have is decided at run time, so the gate takes the scheduler's word for it.
  - `loop_unknown`: only one of a receipt and the scheduler places the task in a loop, for example
    because an older copy of this package wrote the receipt.
  - **Reruns.** A rerun of a loop replaces iterations, and the new ones have another `region_id`.
    `task_states` reads it from the REST answer, and a receipt of another region than its iteration
    does not count: if the new capsule is lost, the old one does not hide that, and the try is
    `missing_capsule`.
  - `loop_rerun`: a receipt is of a rerun (trajectory 2 or later) or of another region. The gate does
    not decide whether the replaced iterations are complete, so this is never `PASS`. If the rerun
    left no receipt at all, replaced iterations that the scheduler no longer reports can also be
    `unexpected_instance`.
  - `loop_region_unknown`: the region cannot be compared, so an old capsule could stand in for a new
    one. This is so for **every mapped task in a loop**, because Airflow then gives the region of the
    expansion, and for states you made yourself without `region_id`. Such a run is never `PASS`.
  - `iterations_out_of_order`: a try of a later iteration did not start later than every try of an
    earlier one, as for exchanged tries. Running one early iteration again by itself, after a later
    one, gives this too.
  - Put the loop's own gate task in `not_captured`. Airflow names it after the `until` function, for
    example `refine.good_enough`; it is `<group>.__loop_gate` only when `until` is missing or has no
    usable name, as for a lambda.
  - A `NovaVerifyOperator` must be in the loop too, and accepts only a capsule of its own iteration.
    If it cannot read its own position, the answer is `UNKNOWN`.
  - Checked with made receipts and task instances shaped like those of Airflow 3.4.1, not with a real
    loop.
- **Not covered:** no operator that asks Airflow for the task states, no Evidence
  Bundle for the DAG run, no comparison of a capsule's own status with the
  scheduler's state.

## OpenLineage correlation

*Status: experimental.* `lineage.correlate` joins the tries of one task instance
to their capsules, using the receipts and `nova lineage emit-openlineage`:

```python
from novafabric_airflow import lineage

result = lineage.correlate(
    "/mnt/receipts", "/mnt/capsules", dag_id="agent_with_evidence",
    dag_run_id=run_id, task_id="run_agent", map_index=-1, expected_tries=[1],
)
for row in result.rows:
    if row.state == lineage.MATCHED:
        send(row.events)  # your own OpenLineage transport
```

| `state` | Meaning |
|---|---|
| `MATCHED` | One capsule, with the receipt's digest, exported |
| `AMBIGUOUS` | Several capsules for one try, or one capsule claimed by several tries or tasks |
| `UNKNOWN` | No receipt, unknown deployment, capsule unreadable or changed, or not exported. With `row.reason` `unreadable_receipt`: it would match, but the store holds a file that cannot be read as a receipt and may contradict it |

- In a task loop there is one row for each try of each iteration, with `row.iteration` and
  `row.trajectory` (more than 1 after a rerun of the loop). The events do not carry them.
- If the exporter could not read some lines of a capsule file, the row is still `MATCHED` and
  `row.unread_files` names the file: its events do not hold those lines.
- Only a `MATCHED` row has events. They are the exporter's, with the same run id
  and job, plus the run facet `novafabric_airflow`: DAG, run, task, map index,
  try, capsule digest and `identityTrust: self-reported`.
- The facet's `_schemaURL` is the
  [schema file](schemas/0-1-0/NovaFabricAirflowRunFacet.json) on this repository's `main`
  branch. A changed facet gets a new version directory.
- **No double counting:** the events describe the capsule's run, not the Airflow
  task. Task events remain the Airflow OpenLineage provider's.
- A capsule that receipts give to two task instances (another task, map index,
  DAG run or DAG) is `AMBIGUOUS` for both. Only receipts in the same
  `receipt_root` are compared, and since they are unsigned, anyone who can write
  there can turn a match into `AMBIGUOUS`.
- An Airflow run id is free text. If the DAG, run or task id looks like it holds a
  credential (common key shapes, `token=...`, a password in a URL), the facet
  carries `[REDACTED]` instead of it. This is a small pattern list, not a full
  secret scan, and receipts and XCom keep the id as Airflow gave it.
- Nothing is sent. No OpenLineage backend is needed to correlate.
- **Link to the Airflow run.** Pass `parent=lineage.ParentRun(run_id, job_namespace,
  job_name)` with the values of the DAG run's own OpenLineage events to add a
  `ParentRunFacet`. `run_id` is their `runId`, a UUID, not Airflow's `dag_run_id`.
  They are copied, not computed or checked: a wrong id gives a wrong link.
  `row.parent_linked` is `False` if the capsule already names another parent (a
  replay) or you passed the capsule's own run.
- **Not covered:** no OpenLineage backend. The live check only compares the events with
  those that the Airflow OpenLineage provider writes to a file.

## Join to MLflow runs

*Status: experimental. First ships in NovaFabric 0.124.0.* `mlflow_join.join`
checks, for one task instance, whether each try, its capsule and an MLflow run
refer to each other. It reads the correlation receipts, the capsules and the
[MLflow link or publish receipts](../../docs/integrations/mlflow.md) you saved.
It needs no Airflow, MLflow or network, and writes nothing.

```python
import json
from pathlib import Path
from novafabric_airflow import mlflow_join

report = mlflow_join.join(
    "/mnt/receipts", "/mnt/capsules",
    [json.loads(p.read_text()) for p in Path("/mnt/mlflow-receipts").glob("*.json")],
    dag_id="agent_with_evidence", dag_run_id=run_id, task_id="run_agent",
    map_index=-1, expected_tries=[1],
)
for row in report.rows:
    print(row.try_number, row.state, row.reason or row.mlflow_run_id)
```

| `state` | `reason` |
|---|---|
| `JOINED` | none: one unchanged capsule for the try, and one MLflow run that was seen to carry its tags (`published`, `already_linked`, or `already_published` with `matching_runs` 1) |
| `UNKNOWN` | `no_airflow_receipt`, `deployment_unknown`, `capsule_unavailable`, `no_mlflow_receipt`, `mlflow_not_confirmed` (for example only an offline or dry-run link, or an `already_published` receipt without `matching_runs`), `unreadable_receipt` |
| `CONFLICT` | `several_capsules`, `capsule_claimed_twice`, `capsule_changed`, `digest_differs`, `mlflow_conflict`, `several_mlflow_runs`, `mlflow_run_shared` |

- Only a `JOINED` row carries the capsule run id, MLflow run id and digest. The
  report never carries the tracking URI.
- A repeated delivery of the same receipt changes nothing. Each try, map index
  and DAG run is joined on its own.
- **Supply every MLflow receipt you have.** A contradiction in one that is left
  out cannot be seen. A receipt of either kind that cannot be read leaves no row
  `JOINED`, and a receipt directory that cannot be listed raises `OSError`. A dry run that names another MLflow run for the same capsule is a
  `CONFLICT`.
- **Source trust.** Both kinds of receipt are unsigned, and a join is what they
  claimed when they were written. MLflow tags can change later; `check_link`
  reads them again. No seal is verified here, and no scheduler state is read.
- **Two MLflow runs for one capsule** are a `CONFLICT`, and neither is named:
  either two receipts name them, or `matching_runs` in a publish receipt is above 1.
- **Not covered:** no `nova` command and no search of an MLflow server. A second
  MLflow run in an experiment that no receipt is about cannot be seen.

`mlflow_join.join_run` gives the same rows for every task instance of one DAG run:

```python
from novafabric_airflow import completeness

states = completeness.task_states(pages, dag_id="agent_with_evidence", dag_run_id=run_id)
report = mlflow_join.join_run(
    "/mnt/receipts", "/mnt/capsules", mlflow_receipts,
    dag_id="agent_with_evidence", dag_run_id=run_id, states=states,
)
for task in report.rows:
    print(task.task_id, task.map_index, task.row.try_number, task.row.state, task.row.reason)
```

`pages` are the answers of Airflow's REST API, as for the
[completeness gate](#dag-run-completeness-gate). With that list, each try
that Airflow counted and that left no receipt is an `UNKNOWN` row, also for a task you never
meant to capture. Without it (`states=None`) such a try is not shown, and
`missing_tries_checked` is false. In a task loop each iteration that Airflow reports gets rows
for its own tries, but `missing_tries_checked` is false there too: a rerun of the loop replaces
iterations, and Airflow's list does not say which rerun a receipt is of. Airflow stays the system
of record for what ran.

## Check it on a real Airflow

*Status: experimental.* `live/check.py` installs
Airflow 3.4.1, MLflow 3.19.0 and NovaFabric into three virtual environments, starts `airflow
standalone` and `mlflow server`, runs synthetic DAGs (no key, no model) and prints `PASS` or `FAIL`
per check: installation, the installed versions, DAG parsing, success and failure, retries, mapped tasks, timeout and
kill, the archive states, redaction, shell text and tokens in conf, params and a connection, deployment names, the completeness gate, the OpenLineage join and the
join to MLflow runs (retries, mapped tasks, a backfill, failures in another DAG, a missing
side, and two MLflow runs for one capsule).

Use a throwaway Linux machine with Python 3.12 to 3.14, `python3-venv`, 4 CPUs, 8 GB
of memory and 8 GB of disk, from a checkout of the repository:

```bash
python3 integrations/airflow/live/check.py --work ~/nova-airflow-live
```

- It exits 0 only if every check passes. `--nova-wheel FILE` tests that wheel
  instead of one built from the checkout; `--reuse` runs again without installing.
- `--work` must be on a disk: on `tmpfs` or in a container, `capture-and-verify`
  and `exit-code` fail, because the capsules cannot be called archived.
- The network is needed for the installation only. Airflow's API and
  MLflow listen on loopback without a password.
- If Airflow does not start, it stops at once and prints the end of the log.
- On a failure, look at `standalone.log` and `airflow-home/logs` in the work folder.

**Several Python versions.** *Experimental, and not yet run on a real Airflow:* its tests replace
`check.py`. `live/matrix.py` runs `check.py` once for each interpreter, each in its own folder, and
writes `matrix.json` and `matrix.md`, a table with the columns of
[Verified versions](#verified-versions), plus one log per run:

```bash
python3 integrations/airflow/live/matrix.py \
  --python python3.12 --python python3.13 --python python3.14 \
  --work ~/nova-airflow-matrix
```

A row says `passed` only when `check.py` exited 0, reported no failed check and recorded every
version; a version it did not record reads `not recorded`. The runs are one after the other, each
stopped after an hour, and `--nova-wheel FILE` is passed on. The Airflow version does not vary: it
is the one `check.py` installs. The rows under *Verified versions* were made with single runs of
`check.py`, not with this script.

**Overhead.** *Experimental.* `live/overhead.py` times a command that
does nothing: started directly, under `nova capture`, in `NovaCaptureOperator`, and the two forms of
`NovaVerifyOperator`. It uses the environments that `check.py` left:

```bash
W=~/nova-airflow-live
$W/airflow-venv/bin/python integrations/airflow/live/overhead.py \
  --nova $W/nova-venv/bin/nova --work ~/nova-airflow-overhead --out ~/airflow-overhead.json
```

It calls the operators directly, so Airflow's scheduling and its XCom requests are not in the
numbers. `--work` must be a new or empty folder on a disk. The file from `--out` holds every sample,
the versions and the machine. Measure on a machine that does nothing else.

One run on 2026-12-24, 50 rounds, with an unreleased build of NovaFabric that calls itself 0.123.0 (a
version that was never published),
Airflow 3.4.1 and Python 3.12.3 on an AWS `c7i.8xlarge` (32 virtual CPUs, Xeon Platinum 8488C). The
machine had finished another check just before, so its load was still falling when the run began:

| Form | Median | 95th percentile |
|---|---|---|
| the command alone | 9.3 ms | 9.8 ms |
| `nova capture` around it | 685 ms | 699 ms |
| `NovaCaptureOperator` | 710 ms | 711 ms |
| `NovaVerifyOperator` | 524 ms | 532 ms |
| `NovaVerifyOperator` with `require_seal` and a CA bundle | 872 ms | 877 ms |

So a captured task costs about 0.7 s more, and a verify task takes 0.5 to 0.9 s, for a command with
almost no output. Larger outputs were not measured.

A [comparison with Airflow alone and with OpenLineage](compare/README.md) was run once.
OpenLineage with a few lines of code answered as many cases as NovaFabric beside Airflow, for
less; only NovaFabric could tell that a record was changed later.

## What it touches

- **Airflow.** The Task SDK's `BaseOperator`, the task instance in the context, and
  XCom. It never opens Airflow's metadata database, and makes no network request.
- **The machine.** It starts `nova` and your command as the worker's user, with the
  worker's environment, and without a shell. It is not a sandbox.
- **Dependencies.** One: `apache-airflow-task-sdk` (Apache-2.0), which brings Airflow
  itself. NovaFabric does not depend on Airflow, and this package ships none of it.
- **Licences.** PyPI's metadata for the 133 packages that the Task SDK 1.4.1 pulls in at
  Airflow 3.4.1's constraints (Linux, Python 3.12), read on 2026-12-24: 130 are
  permissive. `certifi` and `pathspec` are MPL-2.0. `text-unidecode` offers the Artistic
  License or the GPL. All three come with Airflow. This is a reading of metadata, not
  legal advice. A later reading, of everything the live check installs, is in the
  [assessment](ASSESSMENT.md#licence-assessment).

## Limits

- Without `require_seal`, the check is structural and does **not** detect edited
  content.
- DAG, run, task and try identifiers are what Airflow reported, and the deployment
  is what you named it. Nothing signs them.
- The command's output is not copied to the task log. XCom holds identifiers, the
  capsule path and statuses.
- **Secrets in `arguments`.** The capsule masks a value with a known token shape, a password in a URL,
  the value after a flag such as `--password`, and the value of a key such as `password` in an argument
  that is a JSON object (`{{ dag_run.conf | tojson }}`). A password without a known shape is **kept**
  as a bare argument, and in the command's output unless it stands directly after a name such as `password=`
  and has 8 characters or more, a digit and a letter. See
  [what capture masks](../../docs/architecture/run-capsule.md). Airflow also stores and shows the
  rendered `arguments` itself. Let the command read a secret from its environment instead.
- A worker that ends without a signal the task can handle (SIGKILL, out of memory,
  a lost machine) may leave no capsule or an incomplete one, and the command may
  run on.
- One capsule describes one command, not the whole DAG, and is not a full replay.
