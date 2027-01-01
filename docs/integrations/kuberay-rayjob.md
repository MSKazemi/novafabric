# Ray Core on KubeRay: one RayJob (experimental)

**Use this when you want to** see the [Ray Core adapter](ray-core.md) write capsules from real Ray
worker pods on Kubernetes, on a throwaway [kind](https://kind.sigs.k8s.io/) cluster.

It is a test setup for one path, a RayJob that runs to its end, and for three faults. It is **not** a production deployment, and
KubeRay is not a NovaFabric dependency.

## Run it

From a checkout of this repository, with `docker`, `kind` v0.33.0, `kubectl`, `helm` and `curl`:

```bash
scripts/kuberay_rayjob_smoke.sh
```

It needs about 15 GB of free disk and 10 GB of free memory. It creates its own cluster and kubeconfig, and deletes the
cluster and its two image tags at the end. Set `NOVA_RAYJOB_OUT=<new directory>` to keep the
exported capsules.

| Part | Version |
|---|---|
| Kubernetes (kind node image) | 1.37.0, by digest |
| KubeRay operator and chart | 1.8.0, by digest and SHA-256 |
| Ray | 2.61.0 (Python 3.12, CPU), by digest |
| NovaFabric | built from your checkout |

The Python packages that NovaFabric adds to the Ray image are not pinned. Each capsule records
them in `env.lock`.

## What happens

1. The files in
   [`examples/kuberay-rayjob/`](https://github.com/MSKazemi/novafabric/tree/main/examples/kuberay-rayjob)
   create a namespace, a volume claim and one RayJob with a head pod and two worker pods.
2. The job runs synthetic tasks: one pinned to each worker pod, nested ones, one that fails once
   and is retried by Ray, and an actor. It uses no model, key or user data.
3. Each execution writes a capsule to the volume. The driver writes the list of operations it expects.
4. KubeRay deletes the Ray cluster. A read-only pod then copies the volume out, and each file is
   compared with the SHA-256 computed in the cluster.
5. [`check_export.py`](https://github.com/MSKazemi/novafabric/blob/main/examples/kuberay-rayjob/check_export.py)
   runs in a container without a network. It runs `nova validate` on every capsule, compares the
   attempts with the expected list, and checks that every worker pod wrote one.

## Three faults

Status: run once on 2026-12-24, on a kind cluster with one node (KubeRay 1.8.0, Ray 2.61.0). All three
tasks returned their results, and the check found each loss. That run was made before the capsule of the
full store named its call; the check now requires the name, and has not run on a cluster since.

A second RayJob
([`faults.py`](https://github.com/MSKazemi/novafabric/blob/main/examples/kuberay-rayjob/faults.py))
breaks the capture of three tasks. Each task must still return its result, so the RayJob is
expected to end as `SUCCEEDED`: **its status does not tell you that evidence is missing.**
[`check_faults.py`](https://github.com/MSKazemi/novafabric/blob/main/examples/kuberay-rayjob/check_faults.py)
passes only if the report on the attempts says `partial` and shows each loss:

| Fault | What must be left |
|---|---|
| The capsule store is mounted read-only | No capsule. Only the driver's expected list shows the call, in `missing_logical_ids`. |
| The capsule store is full when the task ends | One directory without `capsule.yaml`, reported as `incomplete_capture`. The hidden lock file beside it names its call. |
| The script deletes a worker pod during a task, and Ray runs the task again | Two attempts of one call. The first is `incomplete_capture`, or a failure if the worker had time to finish its capsule. The second succeeded and does not hide the first. |

## A failure matrix (experimental, not run yet)

A third RayJob
([`matrix.py`](https://github.com/MSKazemi/novafabric/blob/main/examples/kuberay-rayjob/matrix.py))
is written for more cases: a Ray Serve stream that is read to its end, left by the client, or cut
because the replica's pod is deleted; how many requests get a receipt and how late; and a worker pod
that is evicted or scaled down during a task.
[`check_matrix.py`](https://github.com/MSKazemi/novafabric/blob/main/examples/kuberay-rayjob/check_matrix.py)
judges what is left. **It has not run on a cluster**, so this page reports no result of it, and the
list under "Not covered" stays as it is. Run it after the other two jobs with
`NOVA_RAYJOB_MATRIX=1 scripts/kuberay_rayjob_smoke.sh`.

## Rights

- The namespace enforces the Kubernetes `restricted` Pod Security Standard: the operator, Ray and export
  pods run without root, privilege or added capabilities.
- The Ray pods have their own service account, with no role and no token mounted.
- The operator is installed with rights in that namespace only (`singleNamespaceInstall`). Its custom
  resource definitions are cluster-wide.
- Ray's usage statistics are switched off (`RAY_USAGE_STATS_ENABLED=0`).

## When a capsule can be lost

- **The worker process dies during a task.** The capsule directory stays without `capsule.yaml`
  and is reported as incomplete.
- **The capsule store is read-only or full.** The task goes on. The worker's log has a warning, and
  the capsule is absent or incomplete.
- **The pod is gone before the task started.** Nothing shows that the call existed, except the
  driver's own list.
- **The volume is lost.** The capsules are only there until you copy them. With an `emptyDir`
  instead of the volume claim, they go with the pod.

## Not covered

`check_export.py` prints this list at every run (`--list` prints it alone):

- RayService, and Ray Serve requests on KubeRay
- Ray Train workers on KubeRay
- a worker pod that is evicted or scaled down during a task (`check_faults.py`: a deleted one)
- a head pod that restarts, and a RayJob that is retried (`backoffLimit`)
- an outage of a NovaFabric server or collector: the capsules are only files on a volume
- model calls inside a Ray task: the job makes none, so no wire hook is shown to record one
- sealing: the capsules are not sealed, and the check proves consistency, not origin
- several Kubernetes nodes, a ReadWriteMany volume and GPUs
- NetworkPolicy, TLS and token authentication of the Ray dashboard
- the cost of capture: nothing is measured
