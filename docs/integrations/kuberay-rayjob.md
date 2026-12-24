# Ray Core on KubeRay: one RayJob (experimental)

**Use this when you want to** see the [Ray Core adapter](ray-core.md) write capsules from real Ray
worker pods on Kubernetes, on a throwaway [kind](https://kind.sigs.k8s.io/) cluster.

It is a test setup for one path: a RayJob that runs to its end. It is **not** a production deployment, and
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
- **The pod is gone before the task started.** Nothing shows that the call existed, except the
  driver's own list.
- **The volume is lost.** The capsules are only there until you copy them. With an `emptyDir`
  instead of the volume claim, they go with the pod.

## Not covered

`check_export.py` prints this list at every run (`--list` prints it alone):

- RayService, and Ray Serve requests on KubeRay
- Ray Train workers on KubeRay
- a worker pod that is killed, evicted, rescheduled or scaled down during a task
- a head pod that restarts, and a RayJob that is retried (`backoffLimit`)
- an outage of a NovaFabric server or collector: the capsules are only files on a volume
- model calls inside a Ray task: the job makes none, so no wire hook is shown to record one
- sealing: the capsules are not sealed, and the check proves consistency, not origin
- several Kubernetes nodes, a ReadWriteMany volume and GPUs
- NetworkPolicy, TLS and token authentication of the Ray dashboard
- the cost of capture: nothing is measured
