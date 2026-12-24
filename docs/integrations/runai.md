# NVIDIA Run:ai

**Status: experimental**, offline only. Tested on synthetic data, never against a Run:ai
installation: this is not a statement of Run:ai support. There is no connector.

Two pieces exist:

- [`nova evidence runai import` / `verify`](../ops/runai-offline-evidence.md): a signed derived
  statement about one workload from exported records, which can name a Run Capsule.
- [A reference workload](https://github.com/MSKazemi/novafabric/tree/main/examples/runai-reference): a
  synthetic CPU-only agent that runs locally under `nova capture` and walks the whole chain up to a
  verified statement and Evidence Bundle.

## Support matrix

| Item | State |
|---|---|
| One model call and one `record.tool` call captured by `nova capture`, counted against the model server and the tool body | **experimental**, local process only |
| Signed statement naming that capsule, checked against its Evidence Bundle | **experimental**, synthetic records |
| `nova diff` of two runs of the workload | works today for the captured calls |
| Mocked replay | partial: the model call is servable; at the default capture level the tool result is not recorded, so replay refuses that call |
| Scheduling, GPU and audit events | records of what the source claims; never replayed |
| Link from a workload to a run | stated by you; nothing observes it |
| Job or Pod UID, attempt number | **not recorded** |
| Model or tool capture inside a Run:ai or plain Kubernetes pod | **planned**, not measured. The [Kubernetes runner](../cli-reference.md) does not do wire capture |
| Workload manifest or container image for Run:ai | **planned**, not provided |
| Live Run:ai cluster, OpenShift, GPU metrics, scale | **not run** |
| GPU allocation and actual GPU usage | not copied, unknown |
| KAI Scheduler, GPU fractioning, Workload Map, Run:ai MCP | not supported |

## What Run:ai or Kubernetes records add, and what they do not

The Run:ai records say which workload existed, its phase and who acted on it. They say nothing about
the model and tool calls of the agent; the capsule does, and says nothing about scheduling. The
statement holds both and names the link as your statement.

## Compared with the Kubernetes audit log

**Status: experimental, synthetic records only.** NovaFabric can also sign a statement from an
exported [Kubernetes audit log](../ops/k8s-audit-evidence.md). The two are separate statements with
separate verifiers. **No NovaFabric check compares them**, so both can be `PASS` while they tell
different stories. The two tables below are checked by
[a test](../../tests/evidence/test_runai_and_k8s_audit_compared.py) that runs both importers on the
same made-up action: someone starts `train-demo` in the namespace `runai-demo`.

### What each statement records

| Question | Run:ai statement | Kubernetes statement |
|---|---|---|
| Which record | `audit_id`, `request_id` | `audit_id`, `stages`, `terminal`, `source_lines` |
| Who | `subject`, `subject_type` | `user`, `impersonated_user` |
| Did what | `action` | `verb` |
| To what | `workload_id`, `name`, `workload_type`, `entity_type`, `entity_id`, `entity_name` | `resource`, `subresource`, `name`, `object_uid`, `resource_version` |
| Where | `tenant_id`, `cluster_id`, `project_id`, `namespace` | `namespace` |
| With what answer | `result`, `http_status_code` | `response_code` |
| Was it authorized | not recorded | `authorization_decision` |
| When | `timestamp`, `created_at`, `updated_at`, `phase_updated_at`, `completed_at`, `deleted_at` | `request_received_at`, `stage_at` |
| What became of it | `phase`, `k8s_phase` | not recorded |
| Which trace span | not recorded | `spans` |

`audit_id` is each source's own record ID. We know of no field that identifies the same action in
both. The names and the namespace can match, but a name can be reused, so neither importer joins
on it.

### Where they can disagree, and what the verifiers say

| Case | Run:ai statement | Kubernetes statement |
|---|---|---|
| Both record the action | `PASS` | `PASS` |
| They name different actors | `PASS` | `PASS` |
| They name different actions | `PASS` | `PASS` |
| One says it succeeded, the other that it was refused | `PASS` | `PASS` |
| Their times are a day apart | `PASS` | `PASS` |
| The Kubernetes log has other events of the namespace, not this one | `PASS` | `PASS` |
| The Kubernetes log has nothing for the namespace | `PASS` | `UNKNOWN`: `no_records_in_scope` |
| The Run:ai audit log has no record of the workload | `UNKNOWN`: `no_audit_records_linked` | `PASS` |
| The Run:ai audit log was edited after signing | `INVALID`: `source_digest_mismatch` | `PASS` |
| The Kubernetes log was edited after signing | `PASS` | `INVALID`: `source_digest_mismatch` |
| The Run:ai audit log contradicts itself | `INVALID`: `audit_conflicting`, `no_audit_records_linked` | `PASS` |
| The Kubernetes log contradicts itself | `PASS` | `INVALID`: `conflicting_events` |

A `PASS` on both sides means that each file is unchanged since signing and that the importer found
no gap or contradiction inside it. Compare actor, action, answer and time yourself.

### What the public documentation says

Read on 2026-12-24. We have not checked these statements on a cluster.

- **Run:ai does not audit workload submissions**, according to "Limitations" on its
  [Event history](https://docs.nvidia.com/run-ai/self-hosted/documentation/installation-and-configuration/operate/observability/event-history)
  page. For a submission, expect the row "has no record of the workload" above. Our synthetic audit
  record of a `create` shows the format, not something Run:ai is known to write. The same page says
  that the event history table saves events for the last 90 days.
- A Run:ai request goes to the control plane first. Cluster components then bring the workload into
  the cluster and create its pods
  ([Architecture](https://docs.nvidia.com/run-ai/self-hosted/documentation/getting-started/architecture)).
  From this we expect, but have not observed, that the Kubernetes log names a Run:ai component and
  not the person. The page does not say which account to look for.
- A Kubernetes audit log holds only what the cluster's audit policy selects; without a policy file
  nothing is logged
  ([Auditing](https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/)). A missing event does not
  show that nothing happened.

### Not run

- A real Run:ai cluster, or a real export of its workload list or audit log.
- A real Kubernetes audit log of a Run:ai workload or of a plain Job.
- OpenShift.
- GPU nodes, GPU metrics and scale.

## Retries and restarts

Each process run is its own capsule with its own `run_id`. A statement names one capsule, so it does
not verify against the capsule of a retry. Nothing records that two capsules are attempts of one
workload.
