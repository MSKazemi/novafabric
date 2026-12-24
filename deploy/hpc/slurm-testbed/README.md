# SLURM test bed (containers)

**Status: experimental.** A disposable test fixture for NovaFabric's opt-in live SLURM
tests. It is **not a production deployment** and not a model for one: `slurmd` runs as
root inside its container, the munge key lives in a Docker volume, and the whole cluster
shares one host. NovaFabric itself never requires root or privileged containers; this
directory exists only so that the live `SlurmRunner` tests have a real scheduler to talk
to on a laptop, a cloud VM or a CI runner.

## What it is

Four containers, all built from one `Dockerfile` on `ubuntu:24.04` (pinned by digest)
with Ubuntu's own packages: `slurmctld`, `slurmd`, `slurmdbd` and `slurm-client`
(SLURM 23.11), `munge`, and `mariadb-server`. No third-party SLURM image is used.

| Container | Runs | User |
|---|---|---|
| `slurmdbd` | MariaDB (local socket only, no TCP) + `slurmdbd`, so `sacct` has accounting | `mysql`, `slurm` |
| `slurmctld` | `slurmctld`; also the submit node where the tests run | `slurm`; tests as `nova` |
| `c1`, `c2` | `slurmd`; partition `debug` (`Default=YES`) | **root** (SLURM needs it to start job steps as the submitting user) |

`munged` runs as `munge` everywhere. `tini` is PID 1 in each container. No container is
`privileged`, none publishes a host port, and every container sets `no-new-privileges`.

Volumes, all removed by `make slurm-testbed-down`:

- `shared`, mounted at `/shared` on the controller and both compute nodes. It plays the
  shared file system (NFS, Lustre, GPFS on a real cluster): `/shared/src` is a copy of
  the checkout, `/shared/venv` the Python 3.12 venv, `/shared/work` the tests' scratch
  space (`NOVAFABRIC_SLURM_SHARED_DIR`).
- `munge-key`: the munge key, generated from `/dev/urandom` by whichever container starts
  first. It is never committed and never baked into an image.

### Why these choices

- **MariaDB inside the `slurmdbd` container, from Ubuntu's archive** rather than the
  official `mariadb` image: `slurmdbd` connects over the local socket and MariaDB
  authenticates the `slurm` OS user with `unix_socket`, so no database password exists
  anywhere (nothing to generate, store or leak, and the Compose secret guard has nothing
  to flag). It also keeps every package in the test bed from one source.
- **No cgroup plugins.** `ProctrackType=proctrack/linuxproc` and `TaskPlugin=task/none`.
  An unprivileged container has no D-Bus and a read-only `/sys/fs/cgroup`, so the
  autodetected `cgroup/v2` plugin makes `slurmd` exit at start; `cgroup.conf` selects
  `cgroup/v1`, which initialises without touching the cgroup file system and is used by
  nothing afterwards. SLURM 24.05's `CgroupPlugin=disabled` is the clean form; 23.11 does
  not have it. Consequence: jobs are not confined to their CPU or memory allocation.
- **A copy of the checkout, not a bind mount.** `testbed.sh sync` streams the files git
  sees (tracked and untracked, never ignored files such as `.env`) into `/shared/src`, and
  installs it editable into `/shared/venv` with uv 0.14.0 (the version CI pins) and the
  image's system Python 3.12. The test session writes into the tree
  (`tests/conftest.py` mints fixture keys under `tests/fixtures/promote/keys`), so a
  read-only mount does not work, and a read-write mount would let root in a container
  write into your checkout. The venv is `uv sync --frozen`: the base dependencies and the
  `dev` group, no extras.

## How to run

From the repository root (Docker with the Compose plugin, and git):

```bash
make slurm-testbed-up     # build, start, wait until c1 and c2 are idle, copy the tree, create the venv
make test-live-slurm      # re-sync the tree, then the checks below; exits non-zero on the first failure
make slurm-testbed-down   # remove the containers and the volumes
```

`make test-live-slurm` runs, as the unprivileged user `nova` on the submit node:

1. `srun -p debug -N2 hostname` and requires the output to be exactly `c1` and `c2`, so a
   job is proven to run on the compute containers and not on the controller;
2. `pytest tests/test_runners_slurm.py -k Live -v -rs` with `NOVAFABRIC_TEST_LIVE_SLURM=1`,
   `NOVAFABRIC_SLURM_SHARED_DIR=/shared/work` and
   `NOVAFABRIC_SLURM_VENV_PYTHON=/shared/venv/bin/python`; a skipped test counts as a
   failure here;
3. `scripts/live_slurm_smoke.py debug <dir on /shared>`;
4. `scripts/live_slurm_capture_e2e.py debug <dir on /shared>`;
5. `epilog-drain.sh`: installs `../prolog.sh` and `../epilog.sh` (behind a wrapper) as the
   cluster's Prolog and Epilog, builds the spool forwarder, and ends jobs of `nova` that wrote
   events to their spool themselves. It requires that the spool belongs to `nova` alone; that
   the events are all forwarded to a TLS NATS server, or kept and reported in
   `<job id>.epilog.log` when there is no wrapper, the server is down or the pass limit is
   reached; that links and a FIFO which the job plants lead root nowhere; that a process of
   `nova` cannot look into the forwarder, which holds the server's password; and that the node
   is never drained. The configuration it adds is removed afterwards;
6. `ranks.sh`, also on its own as `testbed.sh ranks`. It installs MLflow 3.19.0 (Apache-2.0) from PyPI on
   the shared volume and takes several minutes, because Slurm holds a requeued job for about two:
   - **Four ranks and a requeue.** One job captures four ranks under `srun`, two on each node, is
     requeued and captures them again. It requires eight sealed capsules with the same job id, a
     restart count in the second four only, and **no rank in any of them**, although the job sets
     `NOVAFABRIC_RANK`: `nova capture`
     [does not record it](../../../docs/architecture/run-capsule.md#parent-and-child-capsules-prototype).
   - **A capture stopped half way.** After SIGTERM the capsule is finished, verifies and says
     `aborted`. After SIGKILL there is no manifest, and `nova validate`, `nova verify` and
     `publish_run` refuse what is left.
   - **Offline check, later publish.** The capsules are validated and verified before an MLflow server
     exists. Then one is started, and publishing twice must leave one run for each finished capsule.
   - **Cost.** The `MEASURED:` lines give the time that `nova capture` adds to a command that does
     nothing, with one rank and with four at once, the capsule size and the time to publish. They
     are printed, not compared with a limit, and hold for that machine only.

**Not part of `make test-live-slurm`:** `deploy/hpc/slurm-testbed/testbed.sh offline-mlflow`, which
needs the test bed up and installs MLflow 3.19.0 (Apache-2.0) from PyPI on the shared volume. It takes
the default route away from `c1`, captures and seals a job array of two tasks there (one fails on
purpose), and only then starts an MLflow server on the submit node and publishes the two capsules with
`publish_run` ([guide](../../../docs/integrations/mlflow.md#publishing-offline-runs-later)). It requires
that the job made no connection to the tracking address it was given; that the capsules verify before
the server exists and after it has stopped; that a server which is down changes nothing; that
publishing twice leaves two runs, tagged with identifiers only; and that no job output or path is in
MLflow's files. The route is put back at the end.

Also separate, and with nothing to download: `deploy/hpc/slurm-testbed/testbed.sh requeue`. It
captures a batch job, sends it back to the queue with `scontrol requeue` while it runs, and captures
it again under the same job id. It requires that Slurm reports one restart, that the first capsule
has no `host.slurm.restart_count` and the second has `1`, that both validate, and that the tags for
MLflow differ in the same way. Slurm holds a requeued job for about two minutes, so it takes a few.

Other entry points: `deploy/hpc/slurm-testbed/testbed.sh logs` (every daemon's log),
`testbed.sh shell` (a shell as `nova` on the submit node), `testbed.sh sync`.

The first `up` builds two images and downloads the venv's wheels (a few minutes); later
runs reuse Docker's build cache. `down` keeps the images; remove them with
`docker image rm nova-slurm-testbed-node:local nova-slurm-testbed-dbd:local`.

## What it proves

- `SlurmRunner` submits with `sbatch`, polls to a terminal state and reads the exit code
  from a real `slurmctld`, with `sacct` backed by a real `slurmdbd`.
- The job runs on a different host (container) from the submit node, and the capsule
  directory, the venv and the code reach it only through the shared volume.
- The injected `sitecustomize` fires on the compute node, so wire-level capture records a
  model call made there (`model-calls.jsonl`).

## What it does not prove

- **Not a real HPC fabric.** One host, one kernel, a Docker bridge network. No
  multi-host networking, no InfiniBand, no MPI, no GPUs, no real parallel file system
  (a Docker volume behaves like a local disk: no NFS attribute caching or close-to-open
  consistency delays).
- **No resource enforcement.** Without cgroup plugins, jobs are not confined to their
  allocation, and `sacct` memory and CPU figures are best-effort.
- **One SLURM version** (Ubuntu 24.04's 23.11). Multi-node behaviour on real hardware
  still needs a real cluster.
- **No site policy.** No accounts or QOS are enforced (`AccountingStorageEnforce` is
  unset), a prolog and epilog are configured only during `epilog-drain.sh`, and there is only
  one partition.
- **Offline means no default route.** In `offline-mlflow` the compute node still reaches the other
  containers of the test bed, as a node reaches its cluster. Both array tasks run on one node, and
  the job of several ranks (`ranks`) keeps its default route.
- **One kind of restart.** `requeue` and `ranks` use `scontrol requeue` once, after the first captures
  have ended. A node failure, a preemption and a requeue in the middle of a capture are not tried.
- **Ranks are plain processes.** `srun` starts them and no MPI library is involved. Four is the most
  that the two nodes take, so nothing is known about many ranks that start together.
- **Not the leaf and hub.** The drain proof's jobs write segments with a small script, not
  with an instrumented program, and its destination is a single NATS server, not the leaf and
  hub of [`../README.md`](../README.md).
