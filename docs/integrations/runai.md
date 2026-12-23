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
statement holds both and names the link as your statement. The comparison with the output of a real
Run:ai audit log or a plain Kubernetes Job has not been run.

## Retries and restarts

Each process run is its own capsule with its own `run_id`. A statement names one capsule, so it does
not verify against the capsule of a retry. Nothing records that two capsules are attempts of one
workload.
