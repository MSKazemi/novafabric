# `nova capture` inside an unprivileged pod (experimental)

**Use this when you want to** see what a Kubernetes Job needs to capture its own model and tool
calls, and what its capsule says when it could not.

```bash
NOVA_IN_POD_OUT=/tmp/in-pod scripts/k8s_in_pod_kind_smoke.sh
```

It needs Docker, [kind](https://kind.sigs.k8s.io/) v0.33.0 and `kubectl`, and about 5 GB of free disk.
It creates a throwaway cluster and always deletes it.

**Status: run once, on 2026-12-24**, on a kind cluster with one node (kind v0.33.0, Kubernetes v1.37.0) on
one virtual machine, from commit `29283d0c530`. Both Jobs completed, all 32 files copied from the volume
matched the SHA-256 computed in the cluster, and the offline check passed. What that does not show is under
[Not covered](#not-covered). The tests in this repository run the Jobs' own commands as local processes.

## What happens

1. The script builds an image with NovaFabric from your checkout, `openai` and `mcp`.
2. `stand-ins.yaml` starts a stand-in model and a stand-in MCP server. Both only pretend.
3. Two Jobs run `nova capture` as their command, one after the other:

| Job | Workload | What its capsule must say |
|---|---|---|
| `agent` | `agent.py`: one model call (`openai`) and one MCP tool call (`mcp`) | both calls, and `metadata.wire_capture_hooks` with `openai` and `mcp` |
| `not-python` | `call_model.sh`: a real model call from bash | no call, and `metadata.wire_capture: not-reported` |

4. The volume is copied out, and `check_export.py` checks the copy without a network. Both
   capsules must pass `nova validate` and `nova verify`. No prompt, answer, tool argument, tool
   result or key may be in a pod log, and the model key must be in no exported file. The stand-ins
   count their calls themselves: two model calls and one tool call.

## What the pod needs

- An image with NovaFabric in the same Python environment as the agent.
- One writable volume that outlives the pod. The root file system is read-only, so `HOME`, `TMPDIR` and
  `NOVAFABRIC_HOME` point to the volume.
- For a sealed capsule: a signing key, here from a Secret that is mounted as a file.

It needs no Kubernetes rights. The pods run as user 1000 without a service account token or a
capability, in a namespace that enforces the `restricted` Pod Security Standard. The keys are files,
so they are not in the Job object.

By default a capsule holds the prompts and answers. Protect the volume like the data itself.

## Not covered

- a real model, a real MCP server, TLS and streaming answers
- `nova capture --runner kubernetes`, which still puts no hooks into the pod
- a pod that is restarted, evicted or out of memory (unit tests use a killed local process)
- OpenShift, its Security Context Constraints and random user IDs
- several nodes, a ReadWriteMany volume and a volume that is lost
- a workload that attacks the capture: it runs as the same user and can read the seal key
- who signed: the run makes the seal key itself, so a pass shows that files agree
- the name of the pod, node or image: the capsule does not record them
