# NovaFabric Operator Guide

This guide is for HPC system administrators and platform engineers who deploy
NovaFabric on shared infrastructure — from a single workstation to a multi-node
SLURM cluster or a Kubernetes namespace. NovaFabric captures, replays, diffs, and
audits AI-agent and model runs, turning any command into a portable, schema-valid,
secret-scanned **Run Capsule** you own. This document covers the operational
mechanics: installation, runner configuration, wire-level capture, site-specific
URL-registry customization, cryptographic sealing, and a full Docker Compose
deployment.

### What you will learn

- **The capture mechanism** — how a single `sitecustomize.py` hook loader makes
  every runner work the same way, with no application code changes (§1).
- **Prerequisites** — Python, package install, and what compute nodes need (§2).
- **Four deployment scenarios**, in increasing order of operational constraint:
  Local (§3.1), Docker/OCI (§3.2), SLURM (§3.3), and Kubernetes (§3.4).
- **URL-registry configuration** — how to capture private inference servers
  (Ollama, vLLM, TGI) and site-wide provider mappings (§4).
- **Troubleshooting** — the failure modes actually seen in live-cluster
  validation, with concrete diagnostics (§5).
- **NovaSeal** — opt-in ECDSA P-256 signing, RFC 3161 timestamps, and Merkle-log
  inclusion proofs (§5b).
- **Docker Compose** — the full `nova serve` + Postgres stack, including the
  data-path variables that silently produce empty dashboard tabs if set wrong (§7).

### The mental model

Every runner does exactly one job: guarantee that the capsule directory is
writable, that `sitecustomize.py` is reachable on `PYTHONPATH`, and that all
capsule artifacts are on the local filesystem before `nova capture` returns.
Everything else — Local subprocess, Docker container, SLURM batch job, Kubernetes
Job — is a variation on that theme. The capsule is the source of truth; nothing
leaves the node unless you explicitly push it.

For developer onboarding (contributing code, running tests), see
[CONTRIBUTING.md](../CONTRIBUTING.md). For the complete CLI usage reference (every
command, flag, and default), see [docs/cli-reference.md](cli-reference.md). For the
full NovaSeal configuration reference, see
[docs/novaseal-configuration.md](novaseal-configuration.md).

---

## Table of contents

1. [Deployment model overview](#1-deployment-model-overview)
2. [Prerequisites](#2-prerequisites)
3. [Deployment scenarios](#3-deployment-scenarios)
   - 3.1 [Laptop or single workstation (LocalRunner)](#31-laptop-or-single-workstation-localrunner)
   - 3.2 [Docker or OCI container (DockerRunner)](#32-docker-or-oci-container-dockerrunner)
   - 3.3 [SLURM cluster (SlurmRunner)](#33-slurm-cluster-slurmrunner)
   - 3.4 [Kubernetes (KubernetesRunner)](#34-kubernetes-kubernetesrunner)
   - 3.5 [LSF and PBS/Torque clusters (LSFRunner, PBSRunner) — experimental](#35-lsf-and-pbstorque-clusters-lsfrunner-pbsrunner--experimental)
4. [URL registry configuration](#4-url-registry-configuration)
5. [Troubleshooting](#5-troubleshooting)
   - 5a. [Server environment variables](#5a-server-environment-variables)
- 5b. [NovaSeal configuration](#5b-novaseal-configuration-cryptographic-signing)
   - 5c. [SAML 2.0 SSO (server mode — experimental, partial)](#5c-saml-20-sso-server-mode--experimental-partial)
- 5d. [Server credentials: which token, and what the server must be told](#5d-server-credentials-which-token-and-what-the-server-must-be-told)
6. [What is not supported yet](#6-what-is-not-supported-yet)
7. [Docker Compose deployment (`nova serve` + dashboard)](#7-docker-compose-deployment-nova-serve--dashboard)
   - 7.6 [Deployment mode: dashboard or server (`NOVA_MODE`)](#76-deployment-mode-dashboard-or-server-nova_mode)
8. [Summary and next steps](#8-summary-and-next-steps)

---

## 1. Deployment model overview

NovaFabric is **self-contained**: there is no server, no agent daemon, and no
persistent network service required to capture a run. Capture happens in-process
inside the workload's own Python interpreter.

The mechanism is a `sitecustomize.py` hook loader. When `nova capture` launches a
workload, it materializes this file to a directory that is prepended to
`PYTHONPATH`. Python's import machinery auto-loads `sitecustomize` at interpreter
startup, before any user code runs. The hooks patch `httpx`, `requests`,
`aiohttp`, and `urllib3` transports to intercept outbound HTTP calls and write
structured records to a capsule directory.

Every runner — local subprocess, Docker container, SLURM batch job, Kubernetes
Job — uses this same mechanism. The runner's only job is to ensure:

- `NOVAFABRIC_CAPSULE_DIR` points at a writable directory.
- That directory (or another directory on `PYTHONPATH`) contains `sitecustomize.py`.
- All capsule artifacts from the workload are present on the local filesystem
  before `nova capture` returns.

The capsule directory holds what NovaFabric recorded about a run, including
`capsule.yaml` (manifest), `env.lock` (environment), `model-calls.jsonl` and
`tool-calls.jsonl` (calls seen by the hooks), `outputs/` (stdout, stderr) and
`redaction-proof.json` (secret scan); see the
[full file list](architecture/run-capsule.md#the-files-in-write-order). It is not proof
that nothing else happened: a model or tool call that no hook sees is not recorded.
Capturing a run does not by itself send the capsule to another service; a push, an
export or an event sink is something you run or configure.

---

## 2. Prerequisites

### Python version

Python 3.12 or later is required on every node that runs `nova capture` or any
NovaFabric CLI command. This applies to both the submit node and compute nodes
on SLURM clusters.

### Package installation

Install with `pip` or `uv`. Both work. `uv` is recommended for reproducible
environments:

```bash
# pip
pip install novafabric

# uv (recommended for shared or HPC venvs)
uv pip install novafabric
```

The optional `serve` extra adds the experimental local dashboard (see section 6):

```bash
pip install "novafabric[serve]"
```

A few other narrow extras exist for optional integrations: `clickhouse`
(ClickHouse sink for cost attribution), `nats` (NATS JetStream lineage
consumer), `avro` (Avro capsule-event serialization), `query` (DuckDB
accelerator for `nova query`), and `energy-gpu` (NVML GPU energy readings).
Install everything at once with `pip install
"novafabric[all]"` — this excludes cloud-vendor extras (`worm-*`,
`seal-aws`/`seal-azure`/`seal-gcp`) and agent-framework adapter extras, which
you should install individually for the one vendor/framework you actually use.

To see the full list against your own install rather than this prose, run
**`nova doctor --check-extras`**. It reports every declared extra as complete or
incomplete, names the distributions missing from each, and prints the exact
`pip install 'novafabric[<extra>]'` command. The list comes from the installed
distribution metadata, so it stays correct as extras are added or renamed — this
section can go stale, that output cannot. Exit code stays 0: an omitted extra is
a normal choice, not a failure.

#### Changed in v0.99.0 — a leaner default install

A plain `pip install novafabric` now pulls **113 MB / 42 packages** instead of
412 MB / 50. Four dependencies moved out of the default install into the extras
that actually import them (ADR-0222), because every one of their import sites
was already behind an extra:

| Moved out of core | Now comes from |
|---|---|
| `duckdb` | `scale`, `serve`, `query` |
| `pyarrow` | `scale`, `serve`, `lineage-migration` |
| `python-louvain` | `serve` |
| `clickhouse-connect` | `scale`, `clickhouse` |

`numpy` also disappears from a default install — it only ever arrived
transitively via `python-louvain`.

> **Migration.** If you relied on `duckdb`, `pyarrow`, `clickhouse_connect` or
> `community` being importable after a plain `pip install novafabric`, use
> `pip install 'novafabric[all]'` to restore the previous *importability*, or
> install the narrower extra from the table above. Prefer the narrow extra:
> `[all]` is a **superset** of the old default install, not an equivalent of it
> — it also pulls `compliance`, `spkg`, `scale`, `sigstore`, `janusgraph` and
> the rest, so it ends up considerably larger than the 412 MB you had before.
> These were never part of NovaFabric's public API, but they did work before.

No CLI flag, capsule schema, evidence-bundle format or REST endpoint changed,
and `networkx` deliberately stays in core (the CLI imports it at start-up, and
`nova insights` depends on it). Every default command behaves identically on a
lean install. Where a moved dependency is still reachable, the behaviour is
explicit rather than silent: `nova query` falls back to stdlib `sqlite3` with
identical results and reports `index.engine: "sqlite"`; `nova backup` skips the
derived DuckDB topology cache with a stated reason and still succeeds; `nova
restore` fails loudly rather than reporting an unopened `.duckdb` store as
verified; ClickHouse paths raise an `ImportError` naming
`pip install novafabric[clickhouse]`.

Container and server deployments are unaffected — `deploy/docker/Dockerfile`
installs `[server,serve,clickhouse,lineage-kuzu,lineage-migration]`, which
restores the full surface inside the image.

### What compute nodes need

For any runner that executes on a remote node (SLURM, Kubernetes):

- Python 3.12+ in the same virtual environment (or an identically installed venv
  at the same path) that the submit node uses.
- NovaFabric installed in that venv (`import novafabric` must succeed on the
  compute node).
- Network access to the inference endpoints you want to capture (or none, if the
  workload is expected to fail the connection — capture still records the attempt).

NovaFabric does **not** require internet access for capture, validation, replay,
diff, or local lineage queries. The only outbound traffic is the workload's own AI
API calls, and only if the workload makes them.

### Scheduler tools

| Runner | Required binaries |
|--------|------------------|
| `local` | none beyond Python |
| `docker` | `docker` (daemon must be reachable) |
| `slurm` | `sbatch`, `scontrol`, `sacct` on `PATH`; also `scancel` and `squeue`, to stop a job after a timeout or Ctrl-C |
| `kubernetes` | `kubectl` configured with a reachable cluster |

---

## 3. Deployment scenarios

All four runners share the same capture mechanism (§1) and the same URL registry
(§4). They differ only in where the workload executes and how capsule artifacts
return to the submit node. Pick the runner that matches where your workload runs:

| Runner | `--runner` | Where the workload runs | Key operational constraint |
|--------|-----------|-------------------------|----------------------------|
| Local | `local` (default) | Submit node, as a subprocess | None — self-contained on disk |
| Docker | `docker` | A container on the submit node | Image must have NovaFabric installed |
| SLURM | `slurm` | A batch job on an allocated compute node | Capsule dir **must** be on shared filesystem |
| Kubernetes | `kubernetes` | A Kubernetes `Job` | Namespace RBAC; image must have NovaFabric |

Runner options are given per invocation with `--runner-option key=value`. There is no file for
defaults: earlier versions of this guide described `.novafabric/runners.yaml`, which no release
reads. Keep the options in a small wrapper script instead. The subsections below document each
runner in increasing order of operational constraint.

### 3.1 Laptop or single workstation (LocalRunner)

**Works today.** This is the default runner and requires no configuration beyond
installing the package.

```bash
nova capture python my_agent.py
```

`nova capture` launches `my_agent.py` as a subprocess, injects
`sitecustomize.py` into a temporary directory on `PYTHONPATH`, and writes the
capsule to `$NOVAFABRIC_HOME/capsules/<run-id>/` (override with `NOVAFABRIC_CAPSULE_DIR`).

To validate and inspect a run:

```bash
# Validate the capsule against its schema
nova validate ~/.novafabric/capsules/<run-id>/

# Inspect the manifest directly (capsule.yaml is human-readable)
cat ~/.novafabric/capsules/<run-id>/capsule.yaml
```

`nova validate` accepts a spec file, a capsule directory, or a replay directory.
Because the capsule is a plain directory on disk, every other artifact
(`model-calls.jsonl`, `trace.jsonl`, `outputs/`) is directly readable without any
NovaFabric runtime.

No shared filesystem, no scheduler, no network service needed. The capsule is
self-contained on disk.

**Explicit runner flag** (same as default):

```bash
nova capture --runner local python my_agent.py
```

**Timeout** (default 600 s for `local`, `docker` and `kubernetes`; batch runners differ, see [`--timeout`](cli-reference.md)):

```bash
nova capture --runner local --timeout 120 python my_agent.py
```

### 3.2 Docker or OCI container (DockerRunner)

**Works today.** The workload runs inside a Docker container. The capsule
directory is mounted as a volume so the orchestrator can read artifacts after
the container exits.

**Requirements:**

- `docker` binary on `PATH` on the submit node.
- Docker daemon reachable (check with `docker info`).
- A container image that has NovaFabric installed. The runner does not pick a
  default image. Build your own:

```dockerfile
FROM python:3.12-slim
RUN pip install novafabric
COPY my_agent.py /app/my_agent.py
WORKDIR /app
```

**Basic invocation:**

```bash
nova capture \
  --runner docker \
  --runner-option image=myorg/agent-runtime:abc1234 \
  python my_agent.py
```

**All `runner_options` for DockerRunner:**

| Key | Required | Description |
|-----|----------|-------------|
| `image` | yes | Fully-qualified image reference |
| `network` | no | `--network` value (default: Docker default / bridge) |
| `workdir` | no | Container working directory |
| `user` | no | `--user` value (e.g. `1000:1000`); recommended to avoid root-owned capsule files |
| `extra_volumes` | no | List of `host:container[:opts]` mount strings |
| `extra_env` | no | Dict of additional env vars for the container. Passed as `docker run -e NAME`, never `-e NAME=VALUE` — see below. A `PYTHONPATH` given here is kept behind the capture hook loader, so it does not turn capture off |

**Security posture:** By default the runner passes no `--privileged`, no host PID or
IPC namespace and no Docker-socket mount, and it has no option for `--privileged`,
`--pid` or `--ipc`. It does **not** restrict `runner_options`: `network=host` shares
the host's network, and `extra_volumes` mounts any host path, the Docker socket
included. Whoever can set runner options can control the host's Docker daemon, so
treat them as trusted input when a wrapper or a shared configuration passes them on.

The runner only forwards `NOVAFABRIC_*` environment variables, except those named like a
credential (`NOVAFABRIC_API_KEY`, a `..._PASSPHRASE`), and any keys
specified in `extra_env` into the container. It does not pass through the
full host environment, which would risk leaking credentials into the container
at runtime.

**Values never go on `docker run`'s command line (works today).** Each variable
is passed as `-e NAME`, and its value is placed in the environment of the
`docker` client process, from which Docker copies it into the container. A
process's argv is readable by every user on the host (`ps`,
`/proc/<pid>/cmdline`) for as long as the container runs; its environment is
readable only by the same user and root. Before this change the runner ran
`docker run -e OPENAI_API_KEY=sk-…`, so an `extra_env` API key was visible to
every local user. The same applies to eval containers (`run_eval_container`).

What is still visible:

- `docker inspect <container>` shows the container's environment, values
  included, to anyone who can reach the Docker daemon (on most hosts that is
  root-equivalent already).
- `--runner-option extra_env=K=V` on the `nova capture` command line is itself
  in `nova capture`'s argv; let the workload read the credential from a mounted file
  (mode 0600, `extra_volumes`) instead.
- A variable the `docker` client itself reads — `PATH`, `HOME`, `USER`,
  `TMPDIR`, `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `SSH_AUTH_SOCK`, the proxy
  variables, and anything starting with `DOCKER_`, `BUILDKIT_` or `LD_` — cannot
  be placed in the client's environment without changing which daemon, binary
  or configuration the client uses, so such a name is still passed as
  `-e NAME=VALUE`. A credential among them is not: a proxy URL with a login,
  `DOCKER_AUTH_CONFIG`, and a `DOCKER_*`, `BUILDKIT_*` or `LD_*` name that says it
  holds a login (`..._PASSWORD`, `..._TOKEN`, `..._PAT`) go in an env file that only
  its owner can read and that is removed when `docker run` returns, or by name when
  the client already has that value. The file is made in the system's temporary
  folder. A Docker installed as a snap cannot read that, so for it the file is made
  in your home folder; a `nova capture` that is killed outright (`SIGKILL`) can leave
  a `nova-docker-env-*` file there. A multi-line `DOCKER_AUTH_CONFIG` is put on one
  line. Another credential with a line break cannot go in an env file, so it is
  passed by name, and the Docker client has it in its own environment. Any other
  multi-line value stays on the command line. Do not rely on the name test for a
  credential under another name.

### 3.3 SLURM cluster (SlurmRunner)

**Works today.** This section is the most detailed because SLURM introduces
constraints that do not exist for local or Docker runners.

#### Overview

The SlurmRunner submits a generated batch script on `sbatch`'s stdin (never
`--wrap`; see [How the job is submitted](#how-the-job-is-submitted)), polls for completion
using `scontrol show job` (primary) with `sacct` as a fallback, and reads
stdout/stderr from per-job output files. Capsule artifacts accumulate on a
shared filesystem, then the orchestrator reads them on the submit node after
the job finishes.

Three failure modes were caught and fixed during live-cluster validation
(v0.6.10, v0.6.11, v0.6.12). This section reflects that validated behavior.

#### Shared filesystem requirement

This is the most important operational constraint for SLURM deployments:

**The capsule directory must be on a filesystem shared between the submit node
and every compute node SLURM might allocate.**

If the capsule directory is on node-local storage (e.g. `/tmp` or any path
that is not the cluster's shared scratch/home), the job will fail the moment
the scheduler places it on any node other than the submit node. SLURM gives no
guarantee about which node a job runs on.

Acceptable shared filesystems: NFS, Lustre, GPFS, BeeGFS, any POSIX-compatible
network filesystem that is mounted at the same path on all nodes.

Put the capsule directory there with `--output-dir` (or `NOVAFABRIC_CAPSULE_DIR`).
The runner does not read `NOVAFABRIC_SLURM_SHARED_DIR`; below it is only a shell
variable holding the shared path:

```bash
export NOVAFABRIC_SLURM_SHARED_DIR=/lustre/scratch/myproject
nova capture --runner slurm --runner-option partition=gpu \
  --output-dir "$NOVAFABRIC_SLURM_SHARED_DIR/runs" python my_agent.py
```

The live integration tests read it. When it is unset, they fall back to
node-local `/tmp`, which only works on a single-node cluster.

#### Python environment on compute nodes

The compute nodes must be able to `import novafabric`. The recommended approach
is a shared-filesystem venv:

```bash
# On the submit node, with the shared FS mounted. Python 3.12 or newer, and the
# same interpreter path on every compute node: a venv only links to it.
python3.12 -m venv /lustre/scratch/myproject/nova-venv
/lustre/scratch/myproject/nova-venv/bin/pip install novafabric
```

Then run the workload with that interpreter. The runner has no interpreter
setting of its own: the batch script forwards your `PATH` and runs your command
as given, so name the venv's Python in the command (or put the venv's `bin/`
first on `PATH` before `nova capture`):

```bash
nova capture --runner slurm --runner-option partition=gpu \
  --output-dir /lustre/scratch/myproject/runs \
  /lustre/scratch/myproject/nova-venv/bin/python3 my_agent.py
```

If the venv's site-packages are not self-contained (e.g. you have editable
installs or a non-standard layout), export `PYTHONPATH` before you capture. The
batch script keeps it, after the capsule directory that holds the capture hook
loader:

```bash
export PYTHONPATH=/lustre/scratch/myproject/nova-venv/lib/python3.12/site-packages
```

`NOVAFABRIC_SLURM_VENV_PYTHON` and `NOVAFABRIC_SLURM_VENV_SITE` (table below)
are read only by the live SLURM test, not by the runner.

Alternatively, install NovaFabric at the same absolute path on every compute
node and ensure that path is on the default `PYTHONPATH`. Shared-FS venv is
simpler and is the validated approach.

#### sitecustomize injection

This is how wire-level capture fires on compute nodes.

Before submitting the job, `SlurmRunner` writes `sitecustomize.py` to the
capsule directory. The capsule directory is on shared filesystem, so it is
visible to the compute node. The batch script (sent on `sbatch`'s stdin) prepends the capsule
directory to `PYTHONPATH`. When the compute node's Python starts, it
auto-loads `sitecustomize`, which installs NovaFabric's HTTP hooks before
any user code runs.

Without this injection, the workload runs bare on the compute node: no hooks
install, `model-calls.jsonl` is created but never written to, and the capsule
appears empty. This was the bug fixed in v0.6.11.

If `SlurmRunner` cannot write `sitecustomize.py` to the capsule directory
(e.g. permissions error, filesystem not mounted), the runner returns
`runner_status="failed_setup"` with a diagnostic message before submitting
the job. It does not silently submit a job that will produce empty capsules.

#### Environment variables reference

| Variable | Required | Description |
|----------|----------|-------------|
| `NOVAFABRIC_SLURM_SHARED_DIR` | for live tests | Shared-filesystem base path the live tests write under. The runner does not read it: set the capsule location with `--output-dir` |
| `NOVAFABRIC_SLURM_VENV_PYTHON` | for live tests | Path to Python interpreter in the compute-node-accessible venv; used by the `test_sitecustomize_fires_on_compute` integration test |
| `NOVAFABRIC_SLURM_VENV_SITE` | optional, live tests | Site-packages path the wire-capture live test adds to the compute-node `PYTHONPATH`. The runner does not read it: export `PYTHONPATH` instead |
| `NOVAFABRIC_SLURM_PARTITION` | per-site | Default partition for the site env template |
| `NOVAFABRIC_URL_REGISTRY` | optional | Path to a site-local URL registry file (see section 4) |

`NOVAFABRIC_CAPSULE_DIR` and `NOVAFABRIC_SPAN_ID` are set automatically by the
orchestrator and exported by the batch script the runner pipes to `sbatch`. Do not
set them manually when using `nova capture`.

When the capsule directory was given as a relative path, the orchestrator also sets
`NOVAFABRIC_CAPSULE_DIR_AS_NAMED` (not for the `docker` and `kubernetes` runners), so
that the workload still finds its capsule after it renames its own directory.
NovaFabric sets and reads it; do not set it yourself.

#### runner_options for SlurmRunner

Pass each with `--runner-option key=value`:

| Key | Required | Description |
|-----|----------|-------------|
| `partition` | yes | SLURM partition (queue) to submit to |
| `account` | no | SLURM account / project (`--account`) |
| `qos` | no | Quality of service (`--qos`) |
| `time` | no | Wall-clock limit, e.g. `"01:00:00"` (`--time`). If unset, derived from `--timeout`. With `--timeout` unset, the runner waits 3600 s plus this value before cancelling |
| `nodes` | no | Number of nodes (`--nodes`). Default 1 |
| `gres` | no | Generic resources, e.g. `"gpu:a100:1"` (`--gres`) |
| `mem` | no | Memory request, e.g. `"16G"` (`--mem`) |
| `constraint` | no | Node feature constraint (`--constraint`) |
| `poll_interval_s` | no | How often to poll for job state, in seconds. Default 5.0 |
| `output_dir` | no | Where to write `slurm-<jobid>.out/.err`. Default: capsule directory |
| `extra_env` | no | Variables to export in the job, e.g. `extra_env=LOG_LEVEL=debug,HF_HOME=/scratch/hf`, or as a JSON object of strings, `extra_env='{"LOG_LEVEL":"debug"}'` (needed when a value contains a comma; a malformed one fails setup). The job receives only these, `NOVAFABRIC_*` (minus credentials) and `PATH` (ADR-0270, ADR-0311). Names must be shell identifiers |

#### How the job is submitted

The runner generates a `/bin/sh` batch script — the `export` lines, then `exec` of
your command — and hands it to `sbatch` **on stdin**. It is never passed as
`sbatch --wrap <script>` and never written to the capsule directory: a command line is
readable by every user on the submit host (`ps`, `/proc/<pid>/cmdline`), and the
capsule directory is on a shared filesystem and is sealed into the capsule. SLURM
stores the script with the job, where you and the cluster's administrators can read
it (`scontrol write batch_script <jobid>`).

Every value is single-quoted in the script (`shlex.quote`), so `$`, backticks, `;` and
`&` in an `extra_env` value or a command argument reach the job verbatim; they are not
expanded or executed on the compute node.

> **Credentials in `extra_env`.** The value is visible to the cluster's
> administrators (above), and if you type it on the command line it is in
> `nova capture`'s own argv for the whole run. Prefer a credential the job reads from
> a file in your home directory with mode `0600`.

#### State polling: scontrol and sacct

The runner queries job state using `scontrol show job <jobid>` as the primary
source and falls back to `sacct` if `scontrol` returns nothing (which happens
approximately 5 minutes after a job completes, when `slurmctld` forgets it).

This two-path design matters because many development and minimal SLURM clusters
do not run `slurmdbd`. Without `slurmdbd`, `sacct` times out or returns no data.
`scontrol` reads directly from `slurmctld` memory and works without `slurmdbd`.
The `sacct` fallback handles long-running post-completion queries where
`scontrol` is no longer useful.

If your cluster runs `slurmdbd`, both paths work. If it does not, the primary
`scontrol` path handles the common case.

#### Basic invocation

```bash
nova capture \
  --runner slurm \
  --runner-option partition=gpu \
  --runner-option gres=gpu:a100:1 \
  --runner-option time=01:00:00 \
  --runner-option mem=16G \
  python my_agent.py
```

#### Site environment template

Keep your site values in a small shell file, for example `~/nova-slurm-env.sh`:

```bash
# ~/nova-slurm-env.sh — site values; fill in your own
export NOVAFABRIC_SLURM_SHARED_DIR=/path/to/shared/fs   # mounted on every node
export NOVAFABRIC_SLURM_PARTITION=gpu
export PATH=/path/to/shared/venv/bin:$PATH              # venv with novafabric installed
# export NOVAFABRIC_URL_REGISTRY=/path/to/shared/fs/url_registry.yaml   # see section 4
```

Source it before running `nova capture`. The runner reads neither `SLURM` variable,
so pass both on the command line:

```bash
source ~/nova-slurm-env.sh
nova capture --runner slurm \
  --output-dir "$NOVAFABRIC_SLURM_SHARED_DIR/runs" \
  --runner-option partition="$NOVAFABRIC_SLURM_PARTITION" \
  python my_agent.py
```

Do not commit the file — it contains site-specific paths.

#### Running live integration tests against a real cluster

The test suite includes opt-in live tests that require a reachable SLURM cluster with a
partition named `debug` (the tests submit to that name):

```bash
# The live tests are opt-in: without this they are skipped
export NOVAFABRIC_TEST_LIVE_SLURM=1

# Minimal: echo test (no wire capture)
export NOVAFABRIC_SLURM_SHARED_DIR=/home/vagrant
uv run pytest tests/test_runners_slurm.py::TestSlurmRunnerLiveSmoke::test_echo_succeeds -v

# Full wire-capture e2e (requires venv on shared FS)
export NOVAFABRIC_SLURM_SHARED_DIR=/home/vagrant
export NOVAFABRIC_SLURM_VENV_PYTHON=/home/vagrant/novafabric-venv/bin/python3
uv run pytest tests/test_runners_slurm.py::TestSlurmRunnerLiveSmoke -k sitecustomize -v
```

Both tests were validated against a 3-node cluster running Vagrant + libvirt.
See [v0.6.12 release notes](releases/v0.6.12.md) for the full validation summary.

**Without a cluster (experimental):** `make slurm-testbed-up && make test-live-slurm`
starts a four-container SLURM 23.11 cluster from Ubuntu 24.04 packages (controller and
submit node, two compute nodes, `slurmdbd`), checks that a job runs on a compute
container, then runs the live tests above and `scripts/live_slurm_smoke.py` and
`scripts/live_slurm_capture_e2e.py` against it. `make slurm-testbed-down` removes it with
its volumes. It is a disposable test fixture on one host, not a production deployment
and not a real HPC fabric: see
[`deploy/hpc/slurm-testbed/README.md`](../deploy/hpc/slurm-testbed/README.md) for what
it does and does not prove.

**Job arrays:** one `nova capture` is one capsule, so the runner refuses to submit while
`SBATCH_ARRAY_INX` is set. The LSF runner likewise refuses a `job_name` containing `[` (LSF array
syntax). To capture an array, run `nova capture` inside each array task:
[a job script for that](../examples/hpc-slurm-job/README.md#a-job-array).

**Requeue:** for the same reason a job is submitted as not requeueable: `--no-requeue` for `slurm`
(also when `SBATCH_REQUEUE` is set), `-r n` for `pbs`, `-rn` for `lsf`. A job that is preempted or loses
its node ends and is recorded as `aborted`; run `nova capture` again for a second attempt. A cluster
setting such as Slurm's `ForceRequeueOnFail` can still override this. If you want Slurm to requeue the
job, do not use `--runner slurm`: submit your own batch script with `#SBATCH --requeue` and run
`nova capture` inside it. Each attempt then writes a capsule of its own:
[a requeued job](../examples/hpc-slurm-job/README.md#a-requeued-job).

### 3.4 Kubernetes (KubernetesRunner)

**Experimental.** The runner records no model or tool calls (see the warning below).
The workload runs as a Kubernetes `Job`. The runner submits the
manifest via `kubectl apply`, polls for Job completion, retrieves logs via
`kubectl logs`, tries to copy the in-pod capsule back with `kubectl cp` (see
**Capsule artifact sync** below: this fails once the pod has completed), and then
deletes the Job.

The output, the capsule and the image digest are those of the container named `workload`. When your
cluster adds another container to the pod (a service mesh, a secrets agent), that one is not read, and
its failure to start does not end the run early: the timeout message names it.

**Requirements:**

- `kubectl` on `PATH` configured with a reachable cluster (`kubectl cluster-info`
  must succeed).
- A target namespace with RBAC permissions for the executing principal:
  `create`, `get`, `watch`, `delete` on `jobs` and `pods`; `get` on
  `pods/log` and `pods/exec` (for `kubectl cp`). No `cluster-admin` required.
- A container image that has NovaFabric installed (same requirement as DockerRunner).

**Basic invocation:**

```bash
nova capture \
  --runner kubernetes \
  --runner-option image=myorg/agent-runtime:abc1234 \
  --runner-option namespace=novafabric-runs \
  python my_agent.py
```

**All `runner_options` for KubernetesRunner:**

| Key | Required | Description |
|-----|----------|-------------|
| `image` | yes | Fully-qualified image reference |
| `namespace` | yes | Target namespace (must exist with RBAC) |
| `service_account` | no | Pod `serviceAccountName`; its token is mounted. Without it the pod runs under the namespace's default account and **no token is mounted**, so a workload that calls the Kubernetes API must name an account |
| `node_selector` | no | Dict of node selector labels |
| `resources` | no | Container resources block (requests and limits): a JSON object, `--runner-option resources='{"limits":{"memory":"4Gi"}}'`. Anything else is refused before the Job is submitted |
| `poll_interval_s` | no | Job status poll interval in seconds. Default 2.0 |
| `extra_env` | no | Dict of env vars to place in the pod. **The submitting shell's environment is not inherited** — see below |
| `security_profile` | no | **Experimental.** `restricted`: run as non-root, drop every capability and use the runtime's default seccomp profile. See **Restricted clusters** below |
| `secret_env` | no | **Experimental.** Variables filled from a Kubernetes `Secret`: `NAME=SECRET:KEY[,NAME2=SECRET2:KEY2]`, or a JSON object of strings. The Job carries `valueFrom.secretKeyRef`, never the value — see below |

Any other key is refused before the Job is submitted (`WorkloadNotStarted`, exit code 127),
so that a misspelt `security_profile` cannot run a Job without the hardening. Earlier
versions ignored it.

**Example resources block:**

```yaml
runners:
  kubernetes:
    namespace: novafabric-runs
    service_account: novafabric-runner
    image: myorg/agent-runtime:latest
    resources:
      requests:
        cpu: "2"
        memory: "4Gi"
      limits:
        cpu: "4"
        memory: "8Gi"
```

**How the run ended:**

| What happened | `capsule.yaml` `status` and `error.type` | exit code |
|---|---|---|
| The workload exited 0 | `success` | 0 |
| The workload failed | `failure`, `NonZeroExit` | the container's |
| Out of memory, a signal that the cluster reports as one, or an evicted pod that still shows how the container ended | `aborted`, `KilledBySignal`; the message names which | the container's |
| The Job failed and no pod says how: the pod was deleted or replaced, the lookup failed, or the container itself exited 0 | `aborted`, `OutcomeUnknown` | 1, a placeholder |
| The Job was deleted while it was watched | `aborted`, `KilledBySignal` | 1 |
| The deadline passed | `aborted`, `Timeout` | 124 |
| The deadline passed and the Job's status was never read (RBAC, API server) | `aborted`, `Timeout`; the message says whether the workload completed is not known | 124 |
| The deadline passed and the Job had no pod (pod admission, quota, permissions) | `aborted`, `Timeout`; the message says there was no pod | 124 |
| The image cannot start the command (`StartError`, `ContainerCannotRun`) | `failure`, `WorkloadNotStarted` | 127 |
| The container cannot start (missing Secret or key, unreadable image name) | `failure`, `WorkloadNotStarted` | 127 |
| `kubectl apply` was refused (RBAC, an invalid manifest) | `failure`, `WorkloadNotStarted` | 125 |

The pod is never restarted (`restartPolicy: Never`, `backoffLimit: 0`). If the Job
nevertheless had more than one pod, output is read from one of them only: the capsule says
`metadata.workload_output: incomplete`, and the warning in `outputs/stderr.txt` gives the
number.
A pod lookup that fails is reported as a failed lookup, with `kubectl`'s reason, not as a
missing pod. These cases are tested with a faked `kubectl`, not against a live cluster.

**Restricted clusters** (experimental). By default the Job does not require a non-root user,
so a namespace that enforces the `restricted` Pod Security Standard refuses its pod.
`--runner-option security_profile=restricted` sets `runAsNonRoot: true`, drops all
capabilities and asks for the `RuntimeDefault` seccomp profile. It sets no user id, so the
image must declare a non-root numeric `USER`, or the platform must assign one, as
OpenShift's `restricted-v2` SCC does. This manifest has not been admitted by a live
restricted namespace or an OpenShift cluster.

> ### ⚠ Wire-level capture does not run under the Kubernetes runner
>
> `--runner kubernetes` records **the container log and the exit code**, and
> **no model or tool calls**: `model-calls.jsonl` and
> `tool-calls.jsonl` come back **empty regardless of what the workload did**, and
> the capsule still reports `status: success`.
>
> Its `env.lock` and `host` fields do not describe the pod: the environment lock describes
> the machine that ran `nova`. The capsule names the image and, when the cluster reports it,
> the image digest; it does not name the namespace, pod or node.
> `outputs/stdout.txt` holds the container log, which is the workload's stdout and stderr
> together; `outputs/stderr.txt` holds what `kubectl` and the runner printed.
> `kubectl logs` returns only the latest log file, so the start of a long log that the
> kubelet has rotated (at 10 MiB by default) is missing, and nothing in the capsule says so.
>
> The runner does not inject NovaFabric's capture hook loader into the pod — its
> capsule is an `emptyDir`, so neither the Docker bind-mount nor the SLURM
> shared-filesystem mechanism transfers (defect B3, `ADR-0272` — see the
> [decisions index](decisions.md)).
> **Works today:** the runner says so on stderr and in `capsule.yaml`, for every
> outcome of the run:
>
> | `capsule.yaml` | meaning |
> |---|---|
> | `metadata.wire_capture: unavailable` | no capture hooks ran in the pod; a `model_call_count` or `tool_call_count` of `0` does not mean that no call was made |
> | `metadata.wire_capture_reason` | the same, in words |
> | `metadata.in_pod_capsule_sync: failed` | the copy back from the pod failed: what was written there is missing, or only partly in this capsule |
> | `metadata.in_pod_capsule_sync: damaged` *(experimental)* | the copy reported success, but a `*.jsonl` record in this capsule cannot be read or checked; `nova validate` names the file and, for a whole line that is not a JSON object, the line |
> | `metadata.workload_output: incomplete` | `kubectl logs` failed, or no pod was found: `outputs/` does not hold the workload's whole output. The other runners set the same key when output is missing, for example a job log that never appears or output over the 64 MiB cap ([what else](cli-reference.md#nova-capture-cmd)) |
>
> **Planned:** hooks that the runner itself puts into the pod. It is not implemented.
>
> If you need model-call evidence today, run `nova capture` inside the pod
> ([below](#nova-capture-inside-the-pod-experimental)), or use `--runner docker` (fixed in
> the same release), `--runner slurm`, or `--runner local`.

#### `nova capture` inside the pod (experimental)

A Job of your own can run `nova capture` as its command, without `--runner kubernetes`:

```yaml
command: ["nova", "capture", "-o", "/capsules", "--", "python", "my_agent.py"]
```

The image needs NovaFabric in the same Python environment as the workload, and `/capsules`
must be a volume that outlives the pod. The capsule then says which hooks were active:

| `capsule.yaml` | meaning |
|---|---|
| `metadata.wire_capture_hooks` | the hooks that at least one Python process of the workload had in place, for example `openai, mcp, httpx`. An SDK that is not in the list was not hooked |
| `metadata.wire_capture: not-reported` | no process reported its hooks: the workload is not Python, was started with `python -I`, `-E` or `-S`, has no usable NovaFabric, or its report was not readable. A call count of `0` does not mean that no call was made. Calls can still be recorded, by `nova api-proxy` or an older NovaFabric in the image; others may then be missing |
| `metadata.wire_capture: none-active` | NovaFabric was loaded, but no hook was in place. With `--fast-emit` this is normal when the workload imported no SDK |

`nova evidence completeness <capsule> --coverage` repeats the last two under `not_captured`.
The same entries are written for every runner that loads the hooks, not only in a pod.

Not covered:

- The list is reported by the workload's own processes and is not verified. It does not show
  that every process had hooks, or that a hook saw every call.
- The capsule does not name the pod, namespace, node or image.
- With `--fast-emit`, a process that is killed or ends with `os._exit` lists no hook that was
  installed after it started.
- Any cluster other than the one it ran on: once, on 2026-12-24, on a kind cluster with one node on one
  virtual machine, with stand-ins for the model and the MCP server. The example
  [`k8s-in-pod-capture`](../examples/k8s-in-pod-capture/README.md) has the Jobs, the script, an offline
  check and the list of what that run does not cover.
- A pod that is killed half way leaves a capsule directory without a `capsule.yaml`. The next
  run on the same volume writes its own capsule and does not repair the first one;
  `nova doctor --recover` redacts what was left.

**Environment variables (changed in v0.102.0 — ADR-0270):** the pod receives
**only** `NOVAFABRIC_*` variables, except those named like a credential (a token, password,
passphrase or key), plus anything you name in `extra_env` or `secret_env`. The
environment of the shell you ran `nova capture` in is *not* forwarded.

Previously every variable of the submitting shell was written into the
`Job` object as a literal `value:` — readable by anyone with `get job` in the
namespace and persisted in etcd. If your workload used to pick up a variable
implicitly, name it explicitly now:

```bash
nova capture --runner kubernetes \
  --runner-option image=myorg/agent-runtime:abc1234 \
  --runner-option namespace=novafabric-runs \
  --runner-option extra_env=LOG_LEVEL=debug \
  python my_agent.py
```

> **Do not put credentials in `extra_env`.** Its values become literal `value:`
> entries in the Job object, which is exactly the exposure ADR-0270 closed. Use
> `secret_env` (below), or bake the credential into the image's own secret mount,
> so the value never enters the manifest.

**Credentials from a Secret — `secret_env` (experimental, new in v0.111.0).** Name the
variable and a key of a `Secret` that already exists in the Job's namespace:

```bash
kubectl -n novafabric-runs create secret generic llm-creds --from-file=api-key=./api-key.txt
nova capture --runner kubernetes \
  --runner-option image=myorg/agent-runtime:abc1234 \
  --runner-option namespace=novafabric-runs \
  --runner-option secret_env=OPENAI_API_KEY=llm-creds:api-key \
  python my_agent.py
```

The runner writes `{"name": "OPENAI_API_KEY", "valueFrom": {"secretKeyRef":
{"name": "llm-creds", "key": "api-key"}}}` into the pod spec and the kubelet fills
in the value when the pod starts. The value is never in `nova capture`'s argv or in
the Job object, and the runner never reads the Secret, so it
needs no RBAC verb on `secrets`. What it checks, before anything is submitted
(`failed_setup`, exit `127`):

- every item is `NAME=SECRET:KEY` — a shell-identifier name, a Secret name that is a
  DNS-1123 subdomain (lowercase letters, digits, `-`, `.`; at most 253 characters)
  and a key of letters, digits, `-`, `_` and `.`. An item it cannot read is refused,
  never skipped, and the error names the variable, never what you typed as its value;
- a name appears once, not also in `extra_env`, and is not `NOVAFABRIC_CAPSULE_DIR`
  (the runner sets it);
- a forwarded `NOVAFABRIC_*` variable of the same name is replaced by the reference,
  so its literal value does not ship beside it.

A missing Secret or key is caught while the Job runs, not before it is submitted:
Kubernetes cannot start the container and reports it Waiting with
`CreateContainerConfigError`. While it waits for the Job, the runner also reads the
pod. If a container's waiting reason is `CreateContainerConfigError` or
`InvalidImageName` and stays so for 30 seconds without a gap, the runner deletes the
Job and the run fails at setup (`failed_setup`, exit `127`), naming the reason and
Kubernetes' message (for example `secret "llm-creds" not found`, which names the
Secret, never a value). `ImagePullBackOff` and `ErrImagePull` are often transient,
so they never end the run early; if one was the last reason seen, the timeout
error names it. A pod lookup that fails is logged and the runner keeps polling the
Job. If a run times out and the Job cannot be deleted, the capsule records
`cancelled: false` with the reason, and the error says the Job may still be running. A
`SECRET:KEY` is a reference, not a value: anything typed there is written into the
Job object as a Secret name and key.

**Security posture:** The KubernetesRunner sets `allowPrivilegeEscalation: false`,
`privileged: false`, `hostNetwork: false`, `hostPID: false`, `hostIPC: false`
on every pod it submits. These are hard-coded in the job manifest builder and
cannot be overridden via `runner_options`.

**Capsule artifact sync:** After the workload exits, the runner runs `kubectl cp`
to copy the in-pod capsule directory (`/novafabric/capsule`) back to the
submit node. **Do not expect files from it:** `kubectl cp` runs `tar` inside the
container, and `kubectl` refuses that for a completed pod (`cannot exec into a
container in a completed pod`), which is the pod's state when the copy runs. The
runner then writes `[novafabric] WARNING: the in-pod capsule was not copied back`
with `kubectl`'s message to the capture's stderr and returns the workload's own
result. Files the workload writes under `/novafabric/capsule` are lost with the
Job.

**Live test on a throwaway cluster (experimental):** `make test-live-k8s` runs
`scripts/kind_live_runner_smoke.sh`: it creates a Kind cluster with a unique name (the
Kind release and pinned node image `helm-kind.yml` uses, its kubeconfig in a temp dir so
`~/.kube/config` is untouched), runs `NOVAFABRIC_TEST_LIVE_KUBERNETES=1 pytest
tests/test_runners_kubernetes.py -k Live`, and deletes the cluster on exit, pass or fail.
`NOVA_KIND_WITH_HELM=1` also builds the image from the tree and runs the Helm lifecycle
(`scripts/helm_kind_smoke.sh run`). Requires Docker, `kind` v0.33.0 and `kubectl`.

---

### 3.5 LSF and PBS/Torque clusters (LSFRunner, PBSRunner) — experimental

**Status: experimental.** Both are registered, selectable as `--runner lsf` /
`--runner pbs`, and covered by unit tests, but they have not been exercised on a
live cluster the way `slurm` has. They were previously documented nowhere, which
is not the same as not existing — `nova capture --runner lsf` has been accepted
by the CLI for some time.

Both follow the SLURM model: build a job script, submit it, poll for completion,
and read stdout/stderr back. Wire-level capture works — each uses a fixed
job-script template that puts the hook loader on `PYTHONPATH`. `lsf` pipes its
script to `bsub` on stdin and never writes it to disk, because it carries the
`extra_env` values (as for `slurm`, above). LSF itself quotes the script in the job report it
adds to `stdout.<jobid>.log`; the runner masks the `extra_env` values and secret arguments
there once the job ends, so until then they are readable in that file by anyone who can read
`output_dir`. It waits only a few seconds for the report. If the complete report is not in the
log by then, or the log cannot be rewritten, the values can stay readable in that file (and in
the capsule, where the log is by default): a warning names the file, and `runner_metadata` in the
Python API has `job_report_unmasked: true`. Check the file before you share it. With `lsf`, a `PYTHONPATH` in `extra_env`
is kept behind the hook loader, and the runner's `NOVAFABRIC_CAPSULE_DIR` and
`NOVAFABRIC_SPAN_ID` take precedence over `extra_env`. `pbs` treats `extra_env` the same
way and pipes its script to `qsub` on stdin (works today, unit-tested only). It also keeps
`nova-<run>.pbs` in the capsule directory: a copy with the `extra_env` values and the values
of `--password`/`--token`/`--api-key` style arguments masked, not the file that was submitted.

With `slurm`, `pbs` and `lsf` the job's log files are in the capsule by default, beside the
copies in `outputs/`. Secret redaction, `--masker` and `--pii-subject` apply to them, and to the
kept `.pbs` script, as to any other file of the capsule. With `output_dir` set outside the
capsule, the scheduler's files there are not part of it and are left as written (apart from the
LSF job report masking above).

If `sbatch`, `bsub`, `qsub` or `kubectl apply` rejects a job and its message quotes the
script or manifest, those argument values are masked in the recorded stdout and stderr, as
are `extra_env` values of 8 characters or more or under a credential-like name (works today).
Arguments are single-quoted in both scripts, so the job
sees them verbatim. For `slurm`, `pbs` and `lsf`, an `output_dir` that cannot be created
is a setup failure and nothing is submitted.

**Submit directory (works today, tested against stand-in scheduler commands).** A `slurm`
or `pbs` job changes to the directory `nova capture` was run in before it runs the command.
When the compute node cannot (the directory is not mounted there, for example), the command
is **not** run, even if it uses only absolute paths: the job ends with status 127, its
stderr names the directory, and the run is recorded as a failure with
`error.type: WorkloadNotStarted`.

An `lsf` job is checked differently, and is never moved (experimental: written from LSF's
documented behaviour, not tried on a live cluster). LSF starts it in the submit directory,
or where `DEFAULT_JOB_CWD` or `bsub -cwd` says, and uses `/tmp` on a host that lacks that
directory. A job that is in `/tmp` and cannot enter the submit directory does not run the
command and is recorded as above. A job in any other directory is not checked. So a site
that starts jobs in `/tmp` on purpose must also make the submit directory available there.

**Job logs.** The runners read a log only if it is a regular file. A symbolic link, a FIFO,
a directory or an unreadable file at the log's path is not read: stderr in the capsule says
why, and the run is marked `metadata.workload_output: incomplete`. `output_dir` itself can
be a symbolic link.

```bash
nova capture --runner lsf \
  --runner-option queue=normal \
  --runner-option walltime=2:00 \
  python train.py

nova capture --runner pbs \
  --runner-option queue=default \
  --runner-option nodes=2 --runner-option ppn=8 \
  --runner-option walltime=02:00:00 \
  python train.py
```

| Option | LSF (`bsub`) | PBS (`qsub`) |
|---|---|---|
| queue | `queue` → `-q`, default `normal` | `queue` → `-q`, default `default` |
| size | `n_cores` → `-n`, default 1 | `nodes` / `ppn` → `-l nodes=N:ppn=M`, default 1/1 |
| wall clock | `walltime` → `-W`, `H:MM` | `walltime` → `-l walltime=`, `HH:MM:SS` |
| job name | `job_name` → `-J` | `job_name` → `-N` |
| resources | `resource_requirement` → `-R` | — |
| poll | `poll_interval_s`, default 30.0 | `poll_interval_s`, default 30.0 |
| logs | `output_dir`, default capsule dir | `output_dir`, default capsule dir |
| environment | `extra_env`, exported in the stdin script (ADR-0311) | `extra_env`, exported in the stdin script |

**Preconditions — not verified by the runner; the job fails loudly if wrong:**

- The capsule directory must be on a **shared filesystem** visible to every
  compute host. This is the same requirement as `slurm` and the most common
  cause of an empty capsule.
- The compute-host environment must have `novafabric` importable — typically the
  same virtualenv the submitter uses.

---

## 4. URL registry configuration

The URL registry is a YAML file that maps outbound URL substrings to AI provider
labels. Wire-level hooks consult this registry on every outbound HTTP call to
decide whether to record it and how to classify the `gen_ai.system` field in
`model-calls.jsonl`.

### Bundled defaults

The vendored registry (`src/novafabric/capture/hooks/url_registry.yaml`)
covers the providers below out of the box:

| Match pattern | Provider label |
|---------------|---------------|
| `api.openai.com`, and `us.`, `eu.`, `au.`, `ca.`, `jp.`, `in.`, `sg.`, `kr.`, `gb.`, `ae.api.openai.com` | `openai` |
| `api.anthropic.com` | `anthropic` |
| `api.cohere.com`, `api.cohere.ai` | `cohere` |
| `api.together.ai`, `us-api.together.ai`, `api.together.xyz` | `together` |
| `bedrock-runtime-fips.<region>.amazonaws.com`, `bedrock-mantle.<region>.api.aws` | `aws.bedrock` |
| `api.mistral.ai` | `mistral` |
| `api.replicate.com` | `replicate` |
| `api.groq.com` | `groq` |
| `openrouter.ai`, `eu.openrouter.ai` | `openrouter` |
| `api.perplexity.ai` | `perplexity` |
| `<resource>.openai.azure.com` | `azure.ai.openai` |
| `<resource>.services.ai.azure.com` | `azure.ai.inference` |
| `bedrock-runtime.` | `aws.bedrock` (all regions) |
| `bedrock.` | `aws.bedrock` (control plane) |
| `localhost:11434` | `ollama` |
| `127.0.0.1:11434` | `ollama` |
| `^https://router\.huggingface\.co(:443)?/` (regex) | `huggingface` (experimental, new in v0.109.0) |
| `^https://[a-z0-9][a-z0-9.-]*\.endpoints\.huggingface\.cloud(:443)?/` (regex) | `huggingface.endpoint` (experimental, new in v0.109.0) |
| `^https://generativelanguage\.googleapis\.com(:443)?/` (regex) | `gcp.gemini` (response recorded by the generic wire layer, experimental; new in v0.109.0) |
| `^https://([a-z0-9-]+-)?aiplatform\.googleapis\.com(:443)?/` (regex) | `gcp.vertex_ai` (global and regional; response recorded by the generic wire layer, experimental; new in v0.109.0) |

Every entry is a substring match unless it sets the optional `match_kind: regex`, which is matched
from the start of the URL (`re.match`, case-insensitive). Use it when a substring would also match a
URL that only *contains* your host in its path or query string. An invalid regex makes an explicitly
chosen registry file fail to load, like any other malformed entry.

Ollama at its default port (11434) is captured with no configuration. AWS
Bedrock is captured across all regions (the match string covers any hostname
containing `bedrock-runtime.`).

### Override hierarchy

The registry is loaded using this precedence (first match wins):

1. `$NOVAFABRIC_URL_REGISTRY` — absolute path to a YAML file; explicit per-run
   override.
2. `~/.novafabric/url_registry.yaml` — per-user override; applies to all
   runs by this user.
3. Vendored file inside the package — applies when neither override is present.

**An override file replaces the vendored default entirely.** It does not merge.
If your override omits `api.openai.com`, calls to that endpoint will not be
captured. Always copy in the entries you still need from the vendored file, or
include them explicitly in your override.

### Adding a private inference server

**Case 1: Ollama on a non-default port**

Set `OLLAMA_BASE_URL` (used by `langchain_ollama`) or `OLLAMA_HOST` (used by the
raw `ollama` SDK) to the actual server address. The URL registry reads these
environment variables **at call time**, so they work even when loaded by
`python-dotenv` inside the workload — no manual registry file needed. Only a
request to exactly that host and port is captured, resolved as the ollama client
resolves it (`OLLAMA_HOST=localhost` means `localhost:11434`; `http://host` means
port 80), so another service on the same host is not recorded as a model call:

```bash
# Tunnel on port 11437:
export OLLAMA_BASE_URL=http://localhost:11437
nova capture python agent.py

# Or in a .env file (loaded by python-dotenv in the workload):
echo 'OLLAMA_BASE_URL=http://localhost:11437' >> .env
nova capture python agent.py
```

If you prefer an explicit registry entry (e.g. for a shared site config), create
`~/.novafabric/url_registry.yaml` with an entry for the port. The file replaces the
bundled registry, so list every other endpoint you still want captured:

```yaml
schema_version: "0.1.0"
patterns:
  - match: "localhost:11437"
    gen_ai_system: "ollama"
    transport: "http"
  - match: "localhost:11434"
    gen_ai_system: "ollama"
    transport: "http"
  - match: "127.0.0.1:11434"
    gen_ai_system: "ollama"
    transport: "http"
  - match: "api.openai.com"
    gen_ai_system: "openai"
    transport: "http"
  - match: "api.anthropic.com"
    gen_ai_system: "anthropic"
    transport: "http"
```

**Case 2: vLLM, TGI, llama.cpp, or any OpenAI-compatible server on a remote host**

Write a registry file like this one and point `NOVAFABRIC_URL_REGISTRY` at it (or
save it as `~/.novafabric/url_registry.yaml`). Set `match` to `host:port` of the
inference server:

```yaml
schema_version: "0.1.0"
patterns:
  - match: "gpu-node-01.cluster.local:8000"
    gen_ai_system: "vllm"
    transport: "http"
    notes: "vLLM inference server on gpu-node-01"
  - match: "api.openai.com"
    gen_ai_system: "openai"
    transport: "http"
```

**Case 3: SSH port-forward or kubectl port-forward to a remote server**

If the server is reachable locally via a port forward, match the local address:

```yaml
  - match: "localhost:8001"
    gen_ai_system: "vllm"
    transport: "http"
    notes: "port-forwarded from gpu-node-01:8000"
```

**Case 4: Site-wide override for a SLURM cluster**

Put the registry file on shared filesystem and reference it in the site env file:

```bash
# In your site env file, e.g. ~/nova-slurm-env.sh:
export NOVAFABRIC_URL_REGISTRY=/lustre/scratch/myproject/nova-url-registry.yaml
```

Source the env file before submitting jobs. The `SlurmRunner` forwards
`NOVAFABRIC_URL_REGISTRY` to the compute node's environment via the batch script
(the job receives `NOVAFABRIC_*` minus credentials),
so the compute node's hooks load the site registry.

### Registry file format

The `match` field is a substring check against the full URL string (scheme,
host, port, and path). The first matching entry wins. Order entries from most
specific to least specific.

```yaml
schema_version: "0.1.0"
patterns:
  - match: "host:port/v1"          # more specific path prefix first
    gen_ai_system: "myprovider"
    transport: "http"
    notes: "Optional human-readable note; not emitted in model-calls.jsonl"
  - match: "host:port"             # broader fallback
    gen_ai_system: "myprovider"
    transport: "http"
```

Calls to URLs that match no registry entry are not recorded. This is
intentional — it avoids capturing unrelated HTTP traffic (health checks,
metrics endpoints, object storage) that happens to come from the same process.

---

## 5. Troubleshooting

### model-calls.jsonl is empty or missing

**Cause:** `sitecustomize.py` was not on `PYTHONPATH` when the workload's Python
started, so the hooks never installed.

**For LocalRunner:** This should not happen — the runner creates a temporary
directory with `sitecustomize.py` and injects it via `PYTHONPATH` before
launching the subprocess. If the file is missing, check whether the workload
spawns its own subprocess that does not inherit `PYTHONPATH`.

**For SlurmRunner:** The capsule directory must be on shared filesystem. If the
compute node cannot see `capsule_dir`, it cannot load `sitecustomize.py`. Check:

```bash
# On the compute node (or via srun):
ls -la /path/to/capsule_dir/sitecustomize.py
```

If the file is missing, the capsule directory is not on shared filesystem. Move
it to a path that all nodes can reach.

**For KubernetesRunner:** This is expected: the runner does not put the hooks into the
pod, and `capsule.yaml` says `metadata.wire_capture: unavailable`
([§3.4](#34-kubernetes-kubernetesrunner)). If your own Job runs `nova capture` inside the
pod, look at `metadata.wire_capture_hooks` in its capsule. When the image's Python cannot
`import novafabric`, the hook loader prints an error to stderr and the workload runs
without capture. Check the pod logs:

```bash
kubectl logs <pod-name> -n <namespace>
```

Look for `[novafabric] hook install failed:` in stderr output.

### Capsule directory not visible from compute nodes

**Symptom:** Job exits with a non-zero code immediately, or
`runner_status="failed_setup"` with a message about the capsule directory.

**Cause:** The capsule directory is on node-local storage.

**Fix:** Pass `--output-dir` (or set `NOVAFABRIC_CAPSULE_DIR`) to a path on the
shared filesystem when you run `nova capture`; the orchestrator creates capsule
directories under that base path. It does not read `NOVAFABRIC_SLURM_SHARED_DIR`.

### sbatch submission fails

Check the exit code and stderr returned in `RunnerJobResult`. Common causes:

- `partition` does not exist on this cluster. Run `sinfo -s` to list available
  partitions.
- The user does not have permission to submit to the partition. Check with
  your cluster administrator.
- `sbatch` binary is not on `PATH` on the submit node.

```bash
which sbatch && sbatch --version
```

### scontrol shows no job after completion

`scontrol show job <jobid>` returns "Invalid job id" once `slurmctld` has
forgotten the job (typically 5 minutes after completion). This is normal. The
SlurmRunner uses `sacct` as a fallback in this window. If `sacct` also fails,
confirm that `slurmdbd` is running on the cluster:

```bash
systemctl status slurmdbd
sacct -j <jobid> --format=JobID,State,ExitCode --noheader
```

If neither tool returns data, the runner will time out polling and return
`runner_status="timeout"`. Capsule artifacts may still be present on shared
filesystem; check the capsule directory directly.

### Docker image pull fails

`docker run` uses exit code 125 for its own failures, which include image pull errors.
A workload can also exit with 125, so the runner reports a setup failure ("Workload never
started") only when something shows that Docker failed (works today, tested against a
stand-in `docker`):

1. If the daemon's event log has a `start` event for the container (`docker events`), the
   status is the workload's, whatever its stderr says.
2. Without one, it is a setup failure when stderr has the client's own error line: one that
   starts with `docker: `, `Error response from daemon: `, `See 'docker run --help'` or a
   daemon connection error, or with `Error: ` when `docker --version` says it is Podman.
3. Otherwise the run is recorded as a workload that exited with 125.

A workload can print such a line too. The daemon keeps a limited number of events, so on a
busy host the start event can be gone when it is read; a workload that then both exits 125
and prints such a line is reported as a setup failure. The event query adds up to a few
seconds to a run that exits 125.

To check an image pull:

```bash
docker pull myorg/agent-runtime:abc1234
```

Make sure the image reference is correct and the daemon has pull access
(credentials, registry reachability). The DockerRunner only forwards
`NOVAFABRIC_*` env vars into the container, not `DOCKER_AUTH_CONFIG` or
registry credentials. Pre-pull the image before invoking `nova capture` if
you cannot configure pull credentials at the daemon level.

### Kubernetes kubectl cp fails

`[novafabric] WARNING: the in-pod capsule was not copied back` in the capture's
stderr is expected with `--runner kubernetes`: the copy runs after the workload
exits, and `kubectl cp` cannot read from a completed pod. Re-running the copy by
hand does not work either, and the runner has already deleted the Job. stdout,
the exit status and the submitting machine's environment lock are recorded without
the copy.

### Wire calls to an unlisted endpoint are not recorded

The URL being called does not match any entry in the active URL registry, so the
wire hooks skip it: no record is written at all (there is no
`gen_ai.system=unknown` record — each hook records a request only when
`UrlRegistry.is_known()` is true; `capture/hooks/_httpx.py`, `_requests.py`,
`_urllib3.py`, `_aiohttp.py`). The symptom is a model call that is missing from
`model-calls.jsonl`.

Add an entry to your URL registry override (see section 4). Then check the
active registry path:

```bash
# Which registry file is being loaded?
python3 -c "
from novafabric.capture.hooks._url_registry import load_url_registry, _VENDORED_DEFAULT_PATH
import os
env = os.environ.get('NOVAFABRIC_URL_REGISTRY', '')
user = os.path.expanduser('~/.novafabric/url_registry.yaml')
print('NOVAFABRIC_URL_REGISTRY:', env or '(not set)')
print('user override exists:', os.path.exists(user))
print('vendored default:', _VENDORED_DEFAULT_PATH)
"
```

---

## 5a. Server environment variables

Every value below is read from the environment by `nova server`. All defaults are
the ones the code actually applies, read from a default `ServerConfig` rather
than transcribed. Safety-off switches are **not** here — they are in
[`SECURITY.md`](../SECURITY.md) §Escape hatches, deliberately in one place.

### Outbound webhooks

Disabled by default. This is the only path that leaves the trust boundary.

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_WEBHOOKS_ENABLED` | `false` | Master switch |
| `NOVAFABRIC_SERVER_WEBHOOKS_QUEUE_MAX` | `1000` | Bounds queued events, and each webhook's waiting sends and retries. Past it an event is dropped with an audit entry, or a delivery ends `failed` and can be redelivered unless its payload is over 64 KiB |
| `NOVAFABRIC_SERVER_WEBHOOKS_MAX_ATTEMPTS` | `5` | Retries before a delivery is abandoned |
| `NOVAFABRIC_SERVER_WEBHOOKS_TIMEOUT_S` | `5.0` | Per-attempt HTTP timeout |
| `NOVAFABRIC_SERVER_WEBHOOKS_DELIVERY_RETENTION_DAYS` | `30` | Delivery-record age cap |
| `NOVAFABRIC_SERVER_WEBHOOKS_DELIVERY_RETENTION_ROWS` | `10000` | Delivery-record row cap — whichever bites first |

Webhooks are experimental. Disabling a webhook (`PATCH` with `"disabled": true`) also stops the
retries of deliveries already queued for it: they end `failed` with `webhook is disabled; not sent`
and can be redelivered after you enable it. A ping is still sent. A delivery-log database error is
retried a few times and does not cancel a scheduled retry. If an event still cannot be queued, the
server logs a warning and adds a `webhook.delivery` audit entry with `outcome: error`, `attempt: 0`.

### Usage metering

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_USAGE_METERING_ENABLED` | `true` | Master switch |
| `NOVAFABRIC_SERVER_API_KEYS_ENFORCE_WORKSPACE_BINDING` | `false` | Experimental (ADR-0294): refuse (403) a workspace-bound API key whose workspace does not exist, whose request names another workspace, or that calls a route not limited to one workspace, which includes reading capsules and other stored data ([quotas §per-workspace](ops/quotas-and-rate-limits.md)) |
| `NOVAFABRIC_SERVER_USAGE_FLUSH_INTERVAL_S` | `60.0` | How often the in-memory accumulator is flushed |
| `NOVAFABRIC_SERVER_USAGE_ACCUMULATOR_MAX_ENTRIES` | `10000` | Bound on the accumulator between flushes |
| `NOVAFABRIC_SERVER_USAGE_ROLLUP_RETENTION_MONTHS` | `24` | Aggregated rollups |
| `NOVAFABRIC_SERVER_USAGE_LEDGER_RETENTION_MONTHS` | `3` | Raw ledger rows — deliberately shorter than the rollups |

### Step-up re-authentication

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_STEP_UP_ENABLED` | `false` | Require re-auth for privileged actions |
| `NOVAFABRIC_SERVER_STEP_UP_MAX_AGE_SECONDS` | `300` | How long a step-up stays valid |

Step-up (ADR-0246, experimental) gates role grant/revoke (workspace memberships included), API key
create and rotate, service-account creation, and capsule delete/bulk-delete. Which credentials it
checks:

- **OIDC tokens**: freshness is `auth_time`, else `iat`.
- **Offline tokens** (`nova server issue-token`): freshness is the token's `iat`, its issue
  time. This covers a token minted with `--roles` and a role-less token for a person, which
  takes that person's roles. Such a token goes stale `max_age_seconds` after it is minted
  (5 minutes by default), so with step-up on, mint a fresh token for these actions. A token with
  no usable `iat` is never fresh.
- **Exempt** — no freshness signal: API keys, the local token, and role-less service-account
  tokens (subject `svc:<name>`, roles from bindings), so automation keeps working. A
  service-account token minted with roles is not exempt.

### Storage and identity

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_DB_URL` | — | Not read by `nova serve` (the `backend_type` of its `/api/health`, sent to a caller with a token, reports the SQLite registry it actually opens; before 2026-10-23 this variable flipped that label to `postgres`). It is **not** a migration target: `nova migrate-to-postgres --target` and `nova db` read `NOVAFABRIC_POSTGRES_DSN` |
| `NOVAFABRIC_API_WORKERS` | `1` | ⚠ Read by `SQLiteMetadataStore`, which **refuses to construct** when this is > 1. It is the guard behind "SQLite cannot be shared across writer processes" — see §3 on `--workers` |
| `NOVAFABRIC_AUDIT_LOG_PATH` | `$XDG_DATA_HOME/novafabric/audit.jsonl` when `XDG_DATA_HOME` is set, else `~/.local/share/novafabric/audit.jsonl` (`NOVAFABRIC_HOME` deliberately does not move it) | Hash-chained audit log path. Every writer and reader (exports, promotions, holds, `nova audit-log`, `nova policy explain`, `nova serve`, backup) resolves it the same way, at the moment it is used |

### Rate limiting

Off by default. Per-class token buckets; the audit keys fire when rejections
cross a threshold inside a window, so a burst is logged once rather than per
request.

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_RATE_LIMITS_ENABLED` | `false` | Master switch. Class defaults when on: ingest 100/s burst 200, read 50/s burst 100, admin 10/s burst 20 |
| `NOVAFABRIC_SERVER_RATE_LIMITS_AUDIT_THRESHOLD_REJECTIONS` | `100` | Rejections before an audit event |
| `NOVAFABRIC_SERVER_RATE_LIMITS_AUDIT_WINDOW_SECONDS` | `60` | Window the threshold is counted over |

### Observability

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_SELF_TRACING` | `false` | Emit NovaFabric's own OTel spans |
| `NOVAFABRIC_SERVER_SELF_TRACING_ENDPOINT` | — | OTLP destination for those spans |
| `NOVAFABRIC_SERVER_METRICS_EXEMPT` | `false` | Exempt `/metrics` from auth |
| `NOVA_BUILD_SHA` | — | Build SHA reported in observability output, `nova --version` and `/api/version` (as a stamp, `build_sha_source: "stamp"`). Overrides the commit stamped into a release build; leave it unset to report the stamp |
| `NOVA_COLLECTOR_METRICS_URL` | — | **Deprecated, ignored.** It fed a metrics fallback for the dashboard's collector card that read two metric names the collector never exports, so it never returned data; the collector exports no metrics endpoint. Setting it logs one warning per process. Removed in a future minor release |

### Cluster collector receiver (`collector_app`)

Read by `novafabric.collector_app:create_collector_app` (the Python `POST /capsule`
receiver), not by `nova server`. Full walkthrough:
[cluster-scale tutorial](tutorials/cluster-scale.md#running-the-python-collector-receiver-securely).

| Variable | Default | Effect |
|---|---|---|
| `NOVA_COLLECTOR_TOKEN` | unset (local mode) | Every `POST /capsule` must send `X-Nova-Token: <token>`, from any address. Unset: only loopback callers with a localhost `Host` and no proxy header are served, everyone else gets `403` |
| `NOVA_COLLECTOR_TENANT` | `default` | The tenant the caller is authenticated as; every event is stored under it. The NATS consumer and the DuckDB cost report of `nova serve` read it too: [whose event it is](collector-reference.md#what-the-accumulators-store-of-an-event) |

Each event in a batch needs a string `event_type`; a malformed event (no `event_type`,
a field of the wrong type, a token count out of range) refuses the whole batch with
`422` naming the field. The full event contract is in the
[cluster-scale tutorial](tutorials/cluster-scale.md#running-the-python-collector-receiver-securely).

> **⚠ Set `NOVA_COLLECTOR_TOKEN` whenever anything proxies to the collector.**
> Local mode refuses a request carrying `Forwarded`, `X-Forwarded-*`, `X-Real-IP`
> or `Via`, but it cannot see a same-host reverse proxy that adds none of them —
> nginx's `proxy_pass http://127.0.0.1:8090;` with its defaults connects from
> loopback, sends `Host: 127.0.0.1:8090` and no forwarding header. Behind such a
> proxy **every remote caller looks local** and is served without authentication.
> No setting other than a token closes this; the startup warning says so too.

### API shape

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_BULK_MAX_ITEMS` | `100` | Cap on items per bulk request |
| `NOVAFABRIC_SERVER_PAGINATION_LEGACY_OFFSET_CURSORS` | `true` | Keep accepting legacy offset cursors alongside the current form |
| `NOVAFABRIC_SERVER_MAX_BODY_BYTES` | `16777216` (16 MiB) | `nova server` request-body cap (`server.max_body_bytes`): a larger body is a 413. `POST /v0/capsules` keeps `NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES` |
| `NOVAFABRIC_SERVER_MAX_INFLIGHT_BODY_BYTES` | `67108864` (64 MiB) | Request-body bytes `nova server` holds at once, capsule uploads aside (`server.max_inflight_body_bytes`); a request beyond it is a 503 with `Retry-After`. `0` switches it off. [Bodies in hand](#request-bodies-in-hand-nova-server) |
| `NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES` | `1073741824` (1 GiB) | The same for `POST /v0/capsules` (`server.ingest.max_inflight_upload_bytes`) |
| `NOVAFABRIC_ALLOW_SEALED_DELETE` | off | Experimental (ADR-0206 P2): exactly `1` lets `DELETE /v0/capsules/{id}`, bulk delete and `nova serve`'s `DELETE /api/runs/{id}` remove a NovaSeal-sealed capsule (any `.seal` entry, a file or broken symlink included) instead of refusing with 409 `sealed_capsule`; never overrides a legal hold or WORM lock. Refusals and removals are audited (`run.index_delete_refused`, `run.index_delete`) |
| `NOVAFABRIC_SERVE_ALLOWED_HOSTS` | unset (loopback names only) | Comma-separated host names or IP addresses `nova serve` also answers under, for a reverse proxy that keeps the public `Host` (also `--allowed-host`). Exact match, no wildcards. [Allowed hosts](cli-reference.md#allowed-hosts) (**experimental**) |
| `NOVAFABRIC_SERVE_DEV_CORS` | off | `1`, `true`, `yes` or `on` let a development dashboard on `localhost` or `127.0.0.1`, port 4321 or 4322, call `nova serve` cross-origin. [Development CORS](api-reference.md#cross-origin-dashboards-development-cors) (**experimental**) |
| `NOVA_SERVE_MAX_FILE_BYTES` | `5000000` | `nova serve` per-file read cap |
| `NOVAFABRIC_REDACT_TIME_LIMIT` | `600` | Seconds one redaction may take, `1` to `86400`: `nova redact` (also `--time-limit`) and `POST /api/runs/{run_id}/redact`, local or shared. At the limit nothing is written ([time limit](cli-reference.md#nova-redact-capsule)). Not applied to the scan at the end of a capture |
| `NOVA_SERVE_MAX_DIFF_CALLS` | none (local), `100000` (shared) | Largest comparison `nova serve`'s `GET /api/diff` answers, in model-call and tool-call records of both runs together (also `--max-diff-calls`); a larger one is a 413. `GET /api/runs/{id}` holds one run to it and to the limits below. `nova diff` is not held to it |
| `NOVA_SERVE_MAX_DIFF_BYTES` | none (local), `60000000` (shared) | The same, in bytes of both runs' model-call and tool-call files, or of all of one run's record files for `GET /api/runs/{id}` (also `--max-diff-bytes`; a paged run read is refused above ten times this); either limit refuses. To compare long agent runs on a shared server, raise it and [size memory from the measurements](ops/dashboard-scale.md#diff-of-two-long-runs-measured-not-a-latency-gate). [Local or shared](api-reference.md#long-runs-paging-and-the-comparison-limits) |
| `NOVA_SERVE_MAX_DIFF_VALUES` | none (local), `2400000` (shared) | Most values one `GET /api/diff` parses, counted before parsing (also `--max-diff-values`; [how they are counted](api-reference.md#long-runs-paging-and-the-comparison-limits)) |
| `NOVA_SERVE_MAX_DIFF_DEPTH` | none (local), `100` (shared) | Deepest nesting `GET /api/diff` parses (also `--max-diff-depth`) |
| `NOVA_SERVE_MAX_DIFF_MANIFEST_BYTES` | none (local), `4000000` (shared) | Largest `capsule.yaml` or `env.lock` read by `GET /api/diff` and `GET /api/runs/{id}` (also `--max-diff-manifest-bytes`) |
| `NOVA_SERVE_MAX_DIFF_CONCURRENCY` | none (local), `2` (shared) | Most `GET /api/diff` requests `nova serve` answers at once (also `--max-diff-concurrency`); a further one is a 503 with `Retry-After`. [Local or shared](api-reference.md#long-runs-paging-and-the-comparison-limits) |
| `NOVA_SERVE_MAX_BODY_BYTES` | `16777216` (16 MiB) | `nova serve` request-body cap: a larger body is a 413. The OTLP routes (`/api/otlp/v1/traces`, `/api/otlp/v1/logs`) keep their own 16 MiB cap |
| `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` | `67108864` (64 MiB) on a shared server, off on a loopback-only one | Request-body bytes `nova serve` holds at once, all routes together; a request beyond it is a 503 with `Retry-After`. `0` switches it off. [Bodies in hand](#request-bodies-in-hand-nova-serve) (**experimental**) |

### Request body limits (`nova server`)

Two settings, each for its own routes. Changing one does not change the other, so either may be the
larger.

| Routes | `server.yaml` key | Environment variable | Default |
|---|---|---|---|
| every route except the capsule upload | `max_body_bytes` (top level) | `NOVAFABRIC_SERVER_MAX_BODY_BYTES` | `16777216` (16 MiB); at least `1`, cannot be switched off |
| `POST /v0/capsules` | `ingest.max_upload_bytes` | `NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES` | `268435456` (256 MiB); `0` switches it off |

```yaml
# server.yaml — the defaults, written out
max_body_bytes: 16777216
ingest:
  max_upload_bytes: 268435456
```

The environment variable wins over the file.

- **Over a limit** the answer is `413` with code `payload_too_large`, `details.limit_bytes` and a
  message that names the setting. A declared `Content-Length` over the limit is answered without
  reading the body. A body without one (chunked) is read until it passes the limit; an upload of
  unknown length is allowed 1 MiB more for its multipart framing.
- **Order of checks.** On a route that requires a credential, the credential is checked first: a
  missing or invalid one is answered `401`. A SCIM route that takes a body answers `404` while SCIM
  is disabled. A route that requires no credential (the device sign-in routes and the SAML consumer)
  is judged by its size only. A `GET` or an unknown path that declares a body over the limit is
  answered `413`.
- **Upgrading.** A request body over `max_body_bytes` (16 MiB by default) to any route other than the
  capsule upload is answered `413`. Check integrations that send large JSON, such as SCIM group
  provisioning, and raise `max_body_bytes` if needed. The capsule upload keeps
  `ingest.max_upload_bytes`.
- **Behind a reverse proxy,** its own limit (for example nginx `client_max_body_size`) has to allow at
  least the larger of the two.
- **Concurrency.** Both limits apply to one request. The bytes of all requests together are bounded
  by the two settings in the next section.

### Request bodies in hand (`nova server`)

*Status: experimental.*

| What is counted | `server.yaml` key | Environment variable | Default |
|---|---|---|---|
| bodies on every route but the capsule upload | `max_inflight_body_bytes` (top level) | `NOVAFABRIC_SERVER_MAX_INFLIGHT_BODY_BYTES` | `67108864` (64 MiB, four bodies of the largest size) |
| capsule uploads (`POST /v0/capsules`) | `ingest.max_inflight_upload_bytes` | `NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES` | `1073741824` (1 GiB, four uploads of the largest size) |

- A request that would take the total past its setting is answered **503** `server_busy` with
  `Retry-After: 5` and `details.limit_bytes`. There is no queue.
  With rate limits enabled, the refused request still
  [spends a rate-limit token](ops/quotas-and-rate-limits.md#refused-requests-spend-a-token).
- **Is it safe to send again?** `X-Nova-Admission: busy` on that answer says that no handler saw the
  request. It is absent where a route reads the body itself (the SCIM routes and the SAML consumer)
  and the refusal comes while it reads. The Python client and the TypeScript SDK retry a `POST` only
  with the header, at most 3 times ([Python API](python-api.md#rest-client),
  [TypeScript SDK](../packages/nova-sdk-ts/README.md#retries)); other uploaders can do the same.
  A proxy in front must pass the header through, as nginx does by default.
- Bytes are counted as they arrive and given back when the request ends. A declared `Content-Length`
  reserves nothing; one that already does not fit is answered without reading the body.
- A request that holds part of a total and then sends nothing for 60 seconds is answered **503**
  `body_stalled`, and its bytes are given back. Only the silence is timed, not the whole body, so a
  sender that keeps sending slowly is not cut off. With the total switched off (`0`) nothing is timed.
- A caller whose role the route does not allow is answered **403** before its body is read, so it
  takes no part of a total.
- The requests of one caller (the subject of its token or API key) may hold three quarters of each
  total together, so that one caller cannot take all of it; past that it gets the same **503**, with
  that share in `details.limit_bytes`. A caller's only request is not held to it. The local token and
  `insecure_no_auth` name no particular caller, and no share applies to them.
- A request is never refused for its own size: with nothing else in hand it is served. So each total
  stays within the larger of the setting and the per-request limit, also when the setting is the
  smaller one. `0` switches a setting off.
- Routes that need no credential are counted apart from the others, under the same setting
  `max_inflight_body_bytes`. For the worst case, count that setting twice.
- The totals are per server process: with `--workers N`, multiply by `N`.

**Measured** (2026-12-19; one `nova server` process, SQLite, CPython 3.12 on an AMD Ryzen 5 PRO 4650U
laptop, one run per row; bodies of the largest size, held by the server at the same time). Peak
resident memory of the server process, which is about 103 MB when idle. These are measurements, not
guarantees.

| Bodies | Sent at once | Without the totals | With the defaults (served / 503) |
|---|---|---|---|
| 16 MiB JSON, plain text | 4 | 313 MB | 312 MB (4 / 0) |
| 16 MiB JSON, plain text | 8 | 520 MB | 330 MB (4 / 4) |
| 16 MiB JSON, plain text | 16 | 935 MB | 375 MB (4 / 12) |
| 16 MiB JSON, worst content measured | 1 | 538 MB | 538 MB (1 / 0) |
| 16 MiB JSON, worst content measured | 8 | 3,496 MB | 1,850 MB (4 / 4) |
| 256 MiB upload, one file | 6 | not measured | 123 MB (4 / 2) |
| 256 MiB upload, worst content measured | 6 | 1,679 MB | 1,178 MB (4 / 2) |

Memory follows the content of a body, not only its size: parsed JSON can take many times the bytes
received. An upload's file is spooled to disk, first to the system temporary directory
(`TMPDIR`), so size that for `max_inflight_upload_bytes`, and the temporary space under the
capsule directory for the same plus what the archives unpack to
([ingest limits](ops/server-deployment.md#ingest-limits-experimental)); anything else in the form is
held in memory. Lower the settings on a small host.

#### Connections and clients

**A reverse proxy stays the recommended outer limit.** The two settings bound body bytes only.
`nova server` does not limit connections, or requests per client, and sets no limit on the total time
spent receiving a body (only on silence, above) or sending a response. Request rates can be limited with the
[rate limiter](ops/quotas-and-rate-limits.md) (opt-in).

For any server reached beyond loopback, set those limits at the proxy. An nginx starting point, to
adjust to the fleet (not tested by this project):

```nginx
# http { } context
limit_conn_zone $binary_remote_addr zone=nova_per_client:10m;

# server { } context
limit_conn           nova_per_client 20;   # connections at once per client address
limit_conn_status    503;
client_max_body_size 257m;                 # at least the larger of the two per-request limits
client_header_timeout 30s;
client_body_timeout   60s;                 # longest wait between two reads of a body
send_timeout          60s;                 # longest wait between two writes of a response
```

Keep nginx's default `proxy_request_buffering on`, so that a body reaches `nova server` only once it
has arrived in full. Clients behind one NAT address share a `limit_conn` count. With several proxies
or a load balancer in front, limit by the real client address, not the last hop.

Do not let a proxy, ingress or CDN compress `/api` answers: an attacker who can add text to a run could
read a secret in it from the length of the compressed answer.

Not bounded by these settings: responses that are built and not yet sent.

### Request bodies in hand (`nova serve`)

*Status: experimental.*

`NOVA_SERVE_MAX_BODY_BYTES` bounds one request body (16 MiB by default). Memory under load is about
the number of bodies in flight times that cap, so `nova serve` also bounds the bodies it holds
together:

| Setting | Default | Meaning |
|---|---|---|
| `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` | `67108864` (64 MiB, four bodies of the default cap) on a **shared** server; **off** on a server only this machine reaches | Request-body bytes held at once, all routes together, the OTLP routes included. `0` switches it off |

- **Which server is shared** is decided as for the [comparison limits](api-reference.md#long-runs-paging-and-the-comparison-limits):
  it binds beyond loopback, has OIDC configured, or lists a host (`--allowed-host`). A setting in
  the environment applies to both kinds. An unusable value (not a whole number of bytes) is not read as
  "no limit": the default is used and the log says so.
- **Upgrading.** A server only this machine reaches behaves as before. A shared server now answers
  **503** `server is busy`, with `Retry-After: 5`, to a request that would take the bodies in hand
  past 64 MiB; with the default per-request cap that is the fifth 16 MiB body at once. There is no
  queue. Set `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES=0` to keep the earlier behaviour.
- Bytes are counted as the server reads them and given back when the request ends. A declared
  `Content-Length` reserves nothing; one that already does not fit is answered without reading the
  body, and the answer carries `X-Nova-Admission: busy` (no handler saw the request, so sending it
  again is safe). A refusal while a body is being read carries no mark. A request is never refused
  for its own size: with nothing else in hand it is served, and the per-request cap bounds it.
- The check of the credential comes first for a body with no declared length; one whose declared
  length does not fit is refused before the credential is looked at, as for the per-request cap.
- When the total is on, a request that holds part of it and then sends nothing for 60 seconds is
  answered **503**, and its bytes are given back.
- The total is per server process: with several processes, multiply by their number.
- **The OTLP routes finish what they started.** When the sender hangs up or its request is cancelled,
  the ingest still runs to its end, and its body stays counted until then. A sender that keeps
  hanging up and sending can therefore fill the budget, and others get 503 until the writes end.
- **What bounds the OTLP routes** (`/api/otlp/v1/traces`, `/api/otlp/v1/logs`): a token, 16 MiB per
  body, and this budget. They have no rate limit. On a server only this machine reaches the budget is
  off: only the pool of worker threads limits how many ingests run at once, and nothing limits how
  many wait. Set `NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES` there if you do not trust every local sender.

**Memory under load: designed bound, not yet measured on a VM.** With the limit, the memory held for
request bodies is bounded by the larger of the setting and the per-request cap, plus what the framework
makes of the bytes it has read (parsed JSON takes more memory than the bytes received). That is the
design, labelled as such until a measurement on a VM, not on a laptop, is recorded here. The script
that makes it is `scripts/bench_serve_bodies.py`: it starts one `nova serve` process, holds N bodies
of 16 MiB at once (each sent but for its last MiB) and reads the process's peak resident memory and how
many requests were served or turned away. For each N in 4, 8 and 16, with and without the limit, and for each content:

```bash
python scripts/bench_serve_bodies.py --clients 16 --body-mib 16 --budget 0          # without
python scripts/bench_serve_bodies.py --clients 16 --body-mib 16 --budget 67108864   # 64 MiB
python scripts/bench_serve_bodies.py --clients 16 --body-mib 16 --content nested    # worst case
```

`--content padding` (the default) sends JSON padded with spaces, plain text. `--content nested` sends
the worst case the script knows: one field holding 100 levels of arrays around a long run of empty
arrays, valid JSON within the per-request cap. An empty array takes about 64 bytes in CPython against 3
bytes of JSON, so it should parse to roughly twenty times the bytes received (an estimate from object
sizes, not a measurement). Other content, and longer runs, are not covered by the script.

The memory of one request about a run with a large file is measured in
[Dashboard scale](ops/dashboard-scale.md).

#### Connections and clients (`nova serve`)

**A reverse proxy stays the recommended outer limit.** The setting bounds body bytes only.
`nova serve` does not limit connections, or requests per client, and sets no time limit on receiving
a body (for sending, see [stalled sends](#reports-not-yet-sent-and-stalled-sends-nova-serve)). For any server reached beyond loopback, set those limits at the proxy;
the nginx starting point for [`nova server`](#connections-and-clients) applies unchanged (a
`limit_conn` per client address, `client_max_body_size` at least the per-request cap,
`client_header_timeout`, `client_body_timeout` and `send_timeout`). Keep `proxy_request_buffering on`,
so that a body reaches `nova serve` only once it has arrived in full. With several proxies or a load
balancer in front, limit by the real client address, not the last hop.

Responses that are built and not yet sent, and sends that make no progress, are bounded apart: see
the next section.

### Reports not yet sent and stalled sends (`nova serve`)

*Status: experimental.*

| Setting | Default | Meaning |
|---|---|---|
| `NOVA_SERVE_SEND_TIMEOUT_S` | `60`, on every server | Seconds a response may make no progress before the connection is reset. `0` switches it off |
| `NOVA_SERVE_MAX_UNSENT_REPORTS` | `8` on a **shared** server and for a proxied request; no cap otherwise | Reports that are being built or waiting for their reader at once: `GET /api/diff`, `/api/reports/...` and the RO-Crate export together. `0` switches it off |

- **A stalled send** is a connection with bytes waiting of which none have gone for the whole
  timeout. A slow client, a large download and a quiet event stream or WebSocket are not stalled.
- On Linux, "gone" includes what the client has acknowledged. On other systems only the server's own
  buffer is seen: the kernel takes data from it in large steps, so a very slow client can be taken
  for a stalled one, and over TLS a stalled send of one large body may not be noticed. Raise or
  switch off the timeout there if that matters, and keep a proxy's `send_timeout`.
- A browser download that is **paused** for longer than the timeout is closed too.
- The timeout is set by `nova serve`. An application that embeds `create_app` in its own server has
  the cap but not the timeout.
- **Over the cap** the answer is **503** with `Retry-After: 5`, before anything is built. There is no
  queue. This is separate from the comparison limit, which covers building only, so a few slow
  readers do not keep others out until the larger cap is full.
- Both are per server process. `nova server` has neither.

### Object store and paths

**Home resolution (works today).** Every home-relative path resolves, in order:
the path's own override variable (e.g. `NOVAFABRIC_DB_PATH`, `NOVAFABRIC_CAPSULE_DIR`,
`NOVAFABRIC_EVIDENCE_DIR`) > `$NOVAFABRIC_HOME/<name>` > `~/.novafabric/<name>`. This
covers the registry, capsules, evidence, the keystore (`keys/`, which the health panel's
`keystore_ok` checks), tokens, the object-store WAL, the dashboard audit log and the
NovaSeal config and nonce store. Unset `NOVAFABRIC_HOME` and the defaults are exactly the
old `~/.novafabric` locations. Deliberately **not** under the home: the per-user keyring
(`~/.config/novafabric`; move it with `NOVAFABRIC_KEYRING_DIR`), the seal bundle store (with `NOVAFABRIC_HOME` unset
it is `$XDG_DATA_HOME/novafabric` or `~/.local/share/novafabric`; older copies under `~/.novafabric` are still read,
and [`nova seal migrate-bundles`](cli-reference.md#nova-seal-migrate-bundles) copies them), and
project-local `./.novafabric/` directories — and the hash-chained audit log, which stays at
`$XDG_DATA_HOME/novafabric/audit.jsonl`, or `~/.local/share/novafabric/audit.jsonl` when
`XDG_DATA_HOME` is unset, whatever `NOVAFABRIC_HOME` says: pointing a shell at another data
home must not hide the existing trail or start a second hash chain beside it. Move it
explicitly with `NOVAFABRIC_AUDIT_LOG_PATH` (deployments put it on the data volume that way).

**Directory variables and sealed capsules (works today).** Do not point `NOVAFABRIC_HOME`,
`NOVAFABRIC_SESSION_DIR`, `NOVAFABRIC_EVIDENCE_DIR`, `NOVAFABRIC_KEYRING_DIR`,
`NOVAFABRIC_RATCHET_DIR` or `TV5_SNAPSHOT_DIR` into a sealed capsule. The sessions, keys,
tokens, holds, dashboards and bundles that would be written there are refused: a command exits
`2`, and the HTTP API answers `409`. A spool (`NOVAFABRIC_SPOOL_DIR`) or OTLP log store
(`NOVAFABRIC_OTLP_LOG_DIR`) in a sealed capsule is skipped with a warning, so the workload
goes on.

| Variable | Default | Effect |
|---|---|---|
| `NOVA_S3_ACCESS_KEY` / `NOVA_S3_SECRET_KEY` | — | ⚠ **Credentials.** Prefer an instance role or a mounted secret; a value here is visible to anything that can read the process environment |
| `NOVA_S3_GOVERNANCE_BUCKET` / `NOVA_S3_COMPLIANCE_BUCKET` | — | Buckets for the dual object store |
| `NOVA_OBJECT_STORE_ENCRYPTION` | off unless `1` | Enables backup object encryption |
| `NOVA_OBJECT_STORE_ALLOW_PLAINTEXT_READS` | off | Legacy-migration opt-in: an encrypted object store returns non-envelope (pre-encryption) objects instead of refusing them with `PlaintextObjectRefusedError` ([encryption-at-rest §2.1](ops/encryption-at-rest.md#21-migrating-a-store-that-already-holds-plaintext)) |
| `NOVA_OBJECT_STORE_LEGACY_INVENTORY` | — | Experimental (ADR-0295): path to a digest-pinned legacy-object inventory; only listed pre-encryption objects whose stored bytes are unchanged are returned ([encryption-at-rest §2.1.1](ops/encryption-at-rest.md#211-narrower-alternative-a-digest-pinned-legacy-inventory-experimental-adr-0295)) |
| `NOVA_OBJECT_STORE_LEGACY_INVENTORY_SHA256` | — | Optional SHA-256 pin of the inventory file; a mismatch refuses startup |
| `NOVA_OBJECT_STORE_REFUSE_V1_ENVELOPES` | off | Experimental strict mode (ADR-0295): refuse unbound v1 envelopes not pinned in the inventory (`LegacyEnvelopeRefusedError`) |
| `NOVAFABRIC_BACKEND` | `sqlite` | Storage backend selector |
| `NOVAFABRIC_JOBS_DB` | — | Jobs database path override |
| `NOVAFABRIC_KEYRING_DIR` | `~/.config/novafabric/keyring` | Promote keyring directory (maker-checker signing keys); resolved when used, never at import |
| `NOVAFABRIC_LOG_DIR` | — | Log directory the support bundle collects from |
| `NOVA_EVIDENCE_DUCKDB_PATH` | — | Evidence DuckDB path |

### Capture

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_CAPTURE_SOCKET` | — | Capture daemon socket path override |
| `NOVAFABRIC_FAST_EMIT` | off unless `1` | Fast-emit mode inside the captured process |
| `NOVAFABRIC_CAPTURE_STRICT` | off | Truthy (`1`/`true`/`yes`/`on`): refuse a capture that would overlap another in the same process (`ConcurrentCaptureRefused`) instead of producing a contended capsule (ADR-0224 OQ-2, works today, opt-in) |
| `NOVAFABRIC_REPLAY_MODE` | set by replay | Experimental. A mocked `nova replay` sets it to `mocked` for the command it runs: framework adapters then write no capsule of their own, and A2A calls and the executing operations of a wrapped Bedrock AgentCore client are refused. Not a setting: do not set it yourself |
| `NOVA_OTLP_SPLIT_TRACES` | off | Experimental (ADR-0344): `1` makes `POST /api/otlp/v1/traces` write one capsule per trace instead of one per request (up to 32 traces per request). Each capsule is finalized on its own, so a split request takes longer; see the user guide, "Seal an OTLP trace export as evidence" |
| `NOVAFABRIC_OTLP_LOG_DIR` | `$NOVAFABRIC_HOME/otlp-logs` | Experimental (ADR-0293): sidecar store for `POST /api/otlp/v1/logs`; outside every capsule, not sealed evidence — back it up separately |
| `NOVAFABRIC_OTLP_LOGS_STORE_BODY` | off | Experimental: also store OTLP log body text and attribute values (secret-redacted, truncated); default stores metadata and a keyed body digest only (HMAC-SHA-256 under `$NOVAFABRIC_HOME/content-digest.key`; records from earlier versions keep a plain `sha256`) |

### Other

| Variable | Default | Effect |
|---|---|---|
| `NOVAFABRIC_SERVER_TOKEN` | — | Pin the local auth token instead of letting the server generate one (see §5d) |
| `NOVAFABRIC_WEBHOOKS_QUEUE_MAX` | `1000` | Accepted as an alias of `NOVAFABRIC_SERVER_WEBHOOKS_QUEUE_MAX` |
| `NOVA_NATS_DUPLICATE_WINDOW_S` | `120` | Lineage consumer de-duplication window in seconds; a value that is not a number above 0 is refused |
| `NOVAFABRIC_TRUTHFUL_QA_OCI_IMAGE` | — | TruthfulQA eval suite image reference. Required, no default (no eval image is published; ADR-0308) |
| `NOVAFABRIC_TRUTHFUL_QA_OCI_DIGEST` | — | Pins that image to an exact digest. Required, no default (ADR-0308) |

---

## 5b. NovaSeal configuration (cryptographic signing)

NovaSeal is the sealing layer beneath the Evidence Bundle: it signs a capsule with
an **ECDSA P-256** DSSE signature, optionally timestamps it via **RFC 3161** (opt-in:
set `tsa_url`, there is no default TSA, ADR-0292), and records an
inclusion proof in an append-only **Merkle log** (the proof is also carried in the capsule's
`log-entry.json`, so `nova verify` works on an auditor's machine with no config and no log).
`nova verify` checks every layer present and exits `0` only if every file the seal covers is
unchanged since signing (a file added later is listed, and fails only with `--strict`); a layer
that was not requested prints `NOT PRESENT` rather than failing. This is what turns
"here is a capsule" into "here is a capsule in which a later edit shows". It does not stop the
holder of the signing key from sealing an edited copy again: see
[sealing and verification](architecture/sealing-and-verification.md).

NovaSeal is **opt-in** — if `$NOVAFABRIC_HOME/novaseal.yaml`
(`~/.novafabric/novaseal.yaml` when `NOVAFABRIC_HOME` is unset) and the
`NOVAFABRIC_SEAL_CONFIG` environment variable are both absent, capture behaves exactly
as before and no sealing occurs. This keeps the default path zero-dependency and
air-gap friendly.

For the full configuration reference (all profiles, env vars, Docker/SLURM
patterns, path resolution order, troubleshooting) see:
**[docs/novaseal-configuration.md](novaseal-configuration.md)**

**Quick start — one command (experimental, ADR-0301):** `nova seal init` creates a
dedicated P-256 key, a local seal CA and a certificate under
`$NOVAFABRIC_HOME/keys/novaseal/` and writes a managed `novaseal.yaml` with no
`tsa_url` (offline). Its identity is **self-asserted**; `nova verify` reports it as
such. Rotate with `nova seal init --force`. It never replaces a `novaseal.yaml` it did
not write, so the manual and KMS configurations below are unaffected.

**Manual — your own key + minimal config:**

```bash
mkdir -p ~/.novafabric
openssl ecparam -name prime256v1 -genkey -noout | \
  openssl pkcs8 -topk8 -nocrypt -out ~/.novafabric/seal.key
openssl req -new -x509 -key ~/.novafabric/seal.key -days 3650 \
  -out ~/.novafabric/seal.crt -subj "/CN=NovaSeal-$(hostname)"
```

```yaml
# ~/.novafabric/novaseal.yaml
profile: local
key_path: ~/.novafabric/seal.key
cert_path: ~/.novafabric/seal.crt
tsa_url: https://freetsa.org/tsr   # opt-in (ADR-0292): omit for no timestamp / no network call
merkle_db: ~/.novafabric/novaseal-merkle.db
```

**SLURM / shared-FS deployments:** the key and certificate can be on the shared filesystem;
`merkle_db:` must be a path local to each node (SQLite is not safe on NFS, Lustre or GPFS). See [novaseal-configuration.md §3.3](novaseal-configuration.md#33-slurm-and-shared-filesystem-deployments).

**Docker deployments:** set `NOVAFABRIC_SEAL_CONFIG` to the mounted config path
and configure `merkle_db:` inside it. See [novaseal-configuration.md §3.2](novaseal-configuration.md#32-docker-and-container-deployments).

**Verify a sealed capsule:**

```bash
nova verify /path/to/capsule/
# Five checks over the capsule and its .seal/ directory:
#   • ECDSA P-256 DSSE signature   → signature_ok=True
#   • RFC 3161 timestamp           → timestamp_ok=True (None when no token: absent, not failed);
#                                    timestamp_trust=anchored | unanchored | absent | invalid
#   • Merkle log inclusion proof   → log_integrity_ok=True (plus the sealer's own log when configured)
#   • manifest binding             → capsule.yaml agrees with the signed payload
#   • evidence binding             → every file's sha256 matches evidence_digests
# It also reports the signer trust level (identity_trust=self-asserted | local-ca-pinned |
# ca-anchored) and fails on recorded workload tampering or a link/special file in the capsule.
# Exits 0 if all checks pass, 1 otherwise, 2 on a usage error (an incompatible flag
# combination). --json prints one JSON object.

# Explicit config path (instead of $NOVAFABRIC_HOME/novaseal.yaml):
nova verify --seal-config ~/configs/novaseal.yaml /path/to/capsule/
```

**Network note:** The TSA request (`tsa_url`) requires outbound HTTPS on port 443.
On air-gapped clusters, set `tsa_url: ""` to skip timestamping, or run a private
TSA inside the cluster and point `tsa_url` at it.

---

## 5d. Server credentials: which token, and what the server must be told

`nova server` accepts three credential classes. Picking the wrong one, or
configuring only half of one, is the most common first-multi-node-deploy failure
(defect B6) — so this section states both halves of each.

| Credential | Shape | Server needs | Use for |
|---|---|---|---|
| **Local token** (ADR-0184) | opaque string | nothing — generated at startup | single-node, loopback |
| **Offline JWT** (ADR-0018/0178) | three dot-separated segments | **`NOVAFABRIC_OFFLINE_KEY_PATH`** | multi-node, airgapped, Slurm |
| **API key** | opaque string | key store | long-lived integrations |

### The local token — single node

Generated on first start, stored at `$NOVAFABRIC_HOME/.server-token` (mode 0600).

It is printed **only when stderr is a terminal**. Under `nohup`, systemd, Docker,
Kubernetes or CI, stderr is a durable, routinely-collected file, so a
non-interactive start prints a **fingerprint and the path** instead — read the
token from the file. That is deliberate (ADR-0263): the token used to land in
plaintext on line 1 of every server log.

If the file cannot be read, is not UTF-8 or holds a character no HTTP header can
carry, `nova server start` refuses to start and leaves the file as it is. Delete
the file to have a new token written, or set `NOVAFABRIC_SERVER_TOKEN`. An absent
or empty file gets a new token, as before.

### Offline JWTs — multi-node

Issue one on the machine holding the signing key:

```bash
nova server issue-token --subject bench@example.com --roles writer,reader --expires-in 30d
```

`--key-path` defaults to `NOVAFABRIC_OFFLINE_KEY_PATH`, else
`~/.novafabric/keys/offline-key.pem`; a keypair is generated if absent. The token
goes to **stdout**, so `TOK=$(nova server issue-token …)` captures only the token.

> **The half that is easy to miss.** The server ignores offline JWTs entirely
> unless it is started with `NOVAFABRIC_OFFLINE_KEY_PATH` set. Without it a
> perfectly valid token is rejected — and until this was fixed the 401 said
> *"Invalid local token"*, sending operators to check the wrong file for a
> credential they never presented.
>
> ```bash
> NOVAFABRIC_OFFLINE_KEY_PATH=~/.novafabric/keys/offline-key.pub nova server start
> ```
>
> **Give the server the `.pub`, not the private key.** Verification accepts
> either — it derives the public key from a private one if no `.pub` sits beside
> it — but shipping the signing key to every server defeats the point of offline
> signing. Issue tokens on one trusted machine; distribute only the public half.

Revoke by token id on each server that accepts the token (experimental):

```bash
nova server revoke-token <jti> --server https://nova.example.com --token "$ADMIN_TOKEN"
```

This calls `POST /v0/admin/offline-tokens/{jti}/revoke` (admin role), which
records the `jti` in that server's registry; every offline-token request checks
it, so the token returns 401 on the next call even on a server that holds only
the `.pub`. The registry is per server — run the command against each one.

⚠ Without `--server`, `nova server revoke-token` marks the token only in
`<key-stem>-tokens.db` beside the key on the host where you run it, and a server
consults only the `<key-stem>-tokens.db` beside its own
`NOVAFABRIC_OFFLINE_KEY_PATH`. A server on another host that holds only the
`.pub` never sees that local revocation. Keep offline tokens short-lived
(`--expires-in`) either way; a service account's token also stops working at
once when the account is disabled (`POST /v0/service-accounts/{id}/disable`),
which also records the token minted at creation in that server's revocation
registry. API keys whose owner is `svc:<name>` of that account are refused too.

### Precedence

API key first, then offline JWT (only when the key path is configured **and** the
bearer is JWT-shaped), then the local token. A JWT-shaped credential is never
compared against the local token — that is what makes the 401 able to name the
class you actually presented.

---

## 5c. SAML 2.0 SSO (server mode — experimental, partial)

**Status: experimental ([ADR-0138](./decisions.md),
spec). Config, SP metadata, role mapping, and the
assertion validation policy work today. Live SAML login (assertion consumption at
the ACS) shipped in v0.73.0 but is **off by default** and requires an explicit
opt-in — see the honest status below.** SAML is a **server-mode-only** concern:
local-first mode (`nova capture|validate|replay|diff|lineage`) never touches it,
and `pip install novafabric` installs zero SAML dependencies.

### Enabling the backend

Add an optional `saml:` block to the server YAML config
(`~/.config/novafabric/server.yaml` or `--config`). Absent block ⇒ backend
disabled ⇒ behavior identical to an OIDC-only deployment.

```yaml
saml:
  enabled: true
  sp_entity_id: "https://nova.example.org/saml/metadata"
  acs_url: "https://nova.example.org/v0/auth/saml/acs"
  sp_cert_path: /etc/novafabric/saml/sp.crt
  sp_key_path: /etc/novafabric/saml/sp.key        # mode 0600, never logged
  subject_attribute: email                         # optional; default: NameID
  allow_idp_initiated: false                       # default false (more replay-exposed)
  clock_skew_seconds: 120                          # hard cap 300
  experimental_acs_enabled: false                  # default false; see honest status below
  idp:
    entity_id: "http://www.okta.com/exk1abcXYZ"
    sso_url: "https://example.okta.com/app/nova/exk1abcXYZ/sso/saml"
    x509_cert_path: /etc/novafabric/saml/okta.crt
  attribute_role_map:
    attribute: groups
    mapping:
      nova-admins: [admin]
      nova-writers: [writer]
      nova-auditors: [auditor, reader]
    default_roles: [reader]                        # never defaults to admin
```

The config is a closed schema: unknown keys, roles outside the six existing
ADR-0018/ADR-0058 roles (`reader,writer,admin,auditor,promoter,approver`), and
`clock_skew_seconds > 300` are rejected at load time. Unmapped attribute values
fail closed to `default_roles` (default `[]`) — never to `admin`. If
`attribute_role_map` is absent, roles come from the existing local
role-assignment table (`nova server assign-role`), same as the OIDC fallback —
which is consulted only once the workspace/org model is in use (ADR-0178);
`assign-role` warns when a row is not in force.

### Registering NovaFabric with the IdP

```bash
nova server saml-metadata --config /etc/novafabric/server.yaml > sp-metadata.xml
# or, from a running server:
curl https://nova.example.org/v0/auth/saml/metadata
```

Hand `sp-metadata.xml` to the IdP administrator. When `sp_cert_path` points at
a readable PEM certificate, the metadata embeds it as the SP signing key.

### Honest status — what works and what refuses

| Piece | Status |
|---|---|
| `server.saml` config block (closed schema, role allow-list, skew cap) | works today |
| `nova server saml-metadata` + `GET /v0/auth/saml/metadata` | works today |
| Attribute→role mapping and assertion validation policy (issuer, audience, time bounds, recipient, replay store, `InResponseTo`, status — spec rules V3–V9, V11) | implemented and tested against synthetic assertions |
| `GET /v0/auth/saml/login`, `POST /v0/auth/saml/acs` — assertion verification | **experimental, opt-in.** Refuses with HTTP 501 (`saml_not_available`) unless `saml.experimental_acs_enabled: true` **and** the `novafabric[saml]` extra is installed. Opted in, the ACS verifies the assertion (401 on any failed rule) |
| SAML login session | **planned** — no credential exists yet: a verified assertion is answered HTTP 501 `saml_session_unavailable` (`details.assertion_verified: true`), not a token. Until then authenticate with OIDC, an API key or an offline token |
| Single Logout (SLO) | future design (ADR-0138 P4) |

**What an assertion must carry.** The ACS rejects an assertion (HTTP 401) that has no
`SubjectConfirmationData@Recipient` (`recipient_missing`), no upper time bound at all —
neither `Conditions@NotOnOrAfter` nor `SubjectConfirmationData@NotOnOrAfter`
(`not_on_or_after_missing`) — or a time attribute that is not an ISO-8601 instant
(`time_malformed`). Every `NotBefore` / `NotOnOrAfter` present, on `Conditions` and on
`SubjectConfirmationData`, is checked against `clock_skew_seconds`. The SAML 2.0 Web
Browser SSO profile already requires a bearer `SubjectConfirmationData` to carry
`Recipient` and `NotOnOrAfter` (SAML Profiles §4.1.4.2), so a conforming IdP sends them.

**What is logged.** An accepted or rejected assertion is recorded in the dashboard audit log
with a SHA-256 hash of the subject, never the NameID itself. Rejections are recorded up to a
limit per hour; see the [API reference](api-reference.md#audit-records-of-nova-server-routes-experimental).
Releases before this change wrote the subject as it was; those lines stay in the log, so treat
an existing `dashboard-audit.jsonl` as holding personal data.

When an assertion has several `AudienceRestriction` elements, each one must name
`sp_entity_id`.

**Why it is off by default:** XML-DSIG signature verification (spec rules V1/V2)
and the XXE-hardened parser (V10) require a SAML library, and ADR-0138 §D5 held
that library as a pre-adoption gate. The gate **closed in v0.73.0**: `signxml`
(Apache-2.0) + `lxml` (BSD) passed the ADR-0024 license audit as Tier A, with no
native `xmlsec`/`libxml2` bundle to audit. Hand-rolling XML signature validation
remains forbidden, and NovaFabric still **refuses to consume assertions rather
than skip signature validation** — without the opt-in (or with the library
missing) the ACS never parses the posted XML.

Enabling it is a deliberate act:

```bash
pip install 'novafabric[saml]'    # signxml + lxml
# then set saml.experimental_acs_enabled: true in the server YAML
```

> **Security-Architect review is a pre-production blocking condition** for this
> path. Setting `experimental_acs_enabled: true` acknowledges the pre-review
> status; do not enable it in production before that review.

If your IdP estate can speak OIDC, use the shipped OIDC backend (ADR-0018)
today; an OIDC bridge (Keycloak/Dex fronting the SAML IdP) remains a documented
interim option.

---

## 6. What is not supported yet

**Corrected 2026-07-30 — this table had gone stale.** Several rows below
had shipped since this section was last updated (some as far back as the
v0.7x/v0.9x releases) but the table still said "planned" / "future design"
against a "v0.2" target. Re-verified against the code in this checkout;
still-genuine gaps are listed below the shipped-items note.

**Shipped since this table was last accurate (do not re-plan these):**

| Capability | Real status | Where |
|---|---|---|
| NovaSeal: Sigstore keyless signing | **experimental, works today** | `--backend sigstore` (§5, §6 troubleshooting above); needs `novafabric[sigstore]` extra + network to Fulcio/Rekor — not usable air-gapped ([air-gapped guide](ops/air-gapped-install.md)) |
| NovaSeal: Cloud KMS (AWS KMS, Azure KV, GCP KMS) | **experimental, works today** | Signing backends `AwsKmsSigningBackend`/`AzureKvSigningBackend`/`GcpKmsSigningBackend` (`novafabric[seal-aws\|seal-azure\|seal-gcp]`); the parallel envelope-encryption *wrapping* backends (`AwsKmsWrappingBackend` etc., ADR-0185) are separately shipped — see [encryption-at-rest.md §4](ops/encryption-at-rest.md). Verified against unit tests and in-memory SDK fakes; end-to-end verification against live cloud credentials is the one piece still outstanding |
| NovaSeal: Postgres Merkle log | **experimental, works today** | `PostgresMerkleLog` (`trust/novaseal/merkle.py`, `novafabric[seal-postgres]`); pass a `postgresql://` DSN as `merkle_db:` (a libpq `host=… password=…` keyword string is refused, never opened as a file name). `verify_consistency()` on this backend is a *sampled* check, not full re-hash |
| Parent/child capsule relationships | **implemented, tested** | `src/novafabric/capsule/{tree_assembler,env_contract,orphan,edge_typer,writer,schema}.py` + `schemas/parent_child_capsule_v1.schema.json` (257 passing tests in `tests/capsule/`) |
| SAML SSO: live login (assertion consumption at the ACS) | **experimental, opt-in** | The ADR-0138 §D5 library gate closed in v0.73.0 (`signxml` + `lxml`, Tier A). `POST /v0/auth/saml/acs` consumes assertions when `saml.experimental_acs_enabled: true` and `novafabric[saml]` is installed; otherwise it still refuses with 501. Security-Architect review remains a pre-production blocking condition — see §5c. A verified assertion is answered 501 `saml_session_unavailable`: no SAML login session exists yet |

**Genuinely still not implemented:**

| Capability | Status | Target |
|------------|--------|--------|
| NovaSeal: X.509 HSM / PKCS#11 (hardware-backed key custody) | planned | unscheduled. Note this is distinct from the already-shipped `x509` **profile** (ADR-0055, `trust/novaseal/x509_identity.py`) — that ships a certificate-pinned signing identity with the key as a local PEM file, not hardware-backed custody |
| SAML SSO: Single Logout (SLO) | future design (ADR-0138 P4) — the `slo:` config block validates, but no SLO endpoint exists | unscheduled |
| Federation across clusters | future design (ADR-0021 §federation-topology) | unscheduled (the "v0.9+" target in earlier drafts of this table has passed without this shipping) |
| interLink K8s-to-SLURM integration | proposed (ADR-0028, no code) | unscheduled |
| Third-party runner plugins (AWS Batch, Modal, etc.) | planned (ADR-0025 §B) | unscheduled |
| Registry merge semantics (override + vendored combined) | planned | unscheduled |

Do not configure production workflows that depend on any of the above. If you
need one of these capabilities, open an issue or follow the RFC process
described in [the RFC process](./governance/rfc-process.md).

---

## 7. Docker Compose deployment (`nova serve` + dashboard)

The bundled `deploy/docker/docker-compose.yml` runs the full dev stack
(Postgres + nova-serve) in a single command. This section documents every
data-path decision you must get right for a correct deployment; mistakes here
result in silent empty tabs in the dashboard rather than error messages.

### 7.1 Stack profiles

| Profile | Services started | Command |
|---------|-----------------|---------|
| *(none — default)* | `postgres` + `nova` | `make dev-up` |
| `prod` | + ClickHouse + NATS + Kafka + PgBouncer + JanusGraph | `make prod-up` |

Both profiles are defined in `deploy/docker/docker-compose.yml`. The `nova`
service depends on `postgres` being healthy before it starts.

> **`make update` note:** rebuilds the `nova` image and does a rolling restart
> with `--no-deps`, so it intentionally does not restart Postgres. If Postgres
> is not already running (e.g. first deploy after a reboot), run
> `make dev-up` instead, or the `nova` container will wait forever for the DB.

### 7.2 Volume mounts

The `nova` service uses three mounts. All host paths default to
`~/novafabric-data/` and can be overridden with `NOVA_DATA_DIR`.

| Container path | Default host path | Purpose |
|---------------|-------------------|---------|
| `/data/capsules` | `$NOVA_DATA_DIR/capsules` | Run capsule directories (written by `nova capture`, read by all tabs) |
| `/data/nova` | `$NOVA_DATA_DIR/nova` | `NOVAFABRIC_HOME` inside the container — registry DB, serve token, signing keys; also the audit log (`audit/`), trust keyring (`keyring/`) and saved views (`views/`) |
| `/data/kuzu` | Docker named volume `kuzu-data` | Empty by default: the dashboard keeps its knowledge graph in `/data/capsules/.nova/kg`. Used only when you point `NOVA_KG_PATH` or `NOVA_KUZU_PATH` at it |

> **Ownership (non-root image):** the container runs as `nova` (uid/gid 1000 —
> the same uid the Helm chart pins in `podSecurityContext`). Docker creates a
> missing bind-mount host path as root, and a root-owned `/data/*` surfaces as
> a loud permission error on the container's first write. Pre-create
> `$NOVA_DATA_DIR` as a user-owned directory (the default `~/novafabric-data`
> already is), or `chown -R 1000` a path that was created by an older, root
> deployment.

**All testbench workloads must write capsules to the host path that maps to
`/data/capsules`.** Do not use a relative `capsules/` path or a symlink inside
the testbench; set `NOVAFABRIC_HOME` (or `NOVAFABRIC_CAPSULE_DIR`) explicitly.
See `deploy/docker/docker-compose.yml` for the exact mount syntax.

### 7.3 Data-path environment variables

The following variables control where the `nova` process inside the container
reads and writes data. Wrong values cause dashboard tabs to show empty results
without any error.

| Variable | Value in Docker | Default outside Docker | Effect |
|----------|----------------|----------------------|--------|
| `NOVAFABRIC_HOME` | `/data/nova` | `~/.novafabric` | Registry DB, serve token, signing keys, dashboard audit log |
| `NOVAFABRIC_AUDIT_LOG_PATH` | `/data/nova/audit/audit.jsonl` | `$XDG_DATA_HOME/novafabric/audit.jsonl`, else `~/.local/share/novafabric/audit.jsonl` | The hash-chained audit log. `NOVAFABRIC_HOME` does not move it |
| `NOVAFABRIC_KEYRING_DIR` | `/data/nova/keyring` | `~/.config/novafabric/keyring` | Trust keyring. `NOVAFABRIC_HOME` does not move it |
| `NOVAFABRIC_VIEWS_DIR` | `/data/nova/views` | `./.novafabric/views` | Saved views. `NOVAFABRIC_HOME` does not move it |
| `NOVAFABRIC_EVIDENCE_DIR` | `/data/capsules/evidence` | `$NOVAFABRIC_HOME/evidence` (`~/.novafabric/evidence`) | Where `nova export-evidence` writes ZIPs; where the Evidence tab reads them |
| `NOVAFABRIC_SERVE_PATH_ROOTS` | *(unset)* | *(unset)* | Extra absolute directories (`:`-separated) that `nova serve` may read and write when a request names a path. Without it, writes are confined to `$NOVAFABRIC_HOME/exports`, `$NOVAFABRIC_HOME/evidence` and `$NOVAFABRIC_EVIDENCE_DIR`, and reads also to `$NOVAFABRIC_HOME` and the capsule dir. Reads never reach the server's secrets (token stores, `.env`, `dek.db`, ratchet state, `config.yaml`, audit logs, and for source paths key material), even under a listed root. Replaces `NOVAFABRIC_SERVE_ALLOW_ANY_PATH`, which is no longer honoured |
| `NOVAFABRIC_METADATA_BACKEND` | `postgres` | `sqlite` | MetadataStore backend |
| `NOVAFABRIC_METADATA_DSN` | `postgresql://nova:${NOVA_POSTGRES_PASSWORD}@postgres:5432/nova` | *(SQLite file)* | DB connection string. The password is a required compose variable with no default (see 7.4) |
| `NOVAFABRIC_METADATA_TENANT_ID` | *(unset)* | *(unset)* | Experimental. UUID of the tenant whose rows a delete without a signed-in tenant (`nova capsule delete`, `nova retention apply`, the dashboard) may remove from a PostgreSQL MetadataStore. Unset: no row is removed and the store is named under `not_erased` ([details](cli-reference.md#nova-capsule-delete-capsule-id)) |
| `NOVAFABRIC_SERVER_BACKEND` | `postgres` | `sqlite` | Server-mode (`nova server start`) backend selector: `sqlite` or `postgres` (overrides `backend:` in `server.yaml`) |
| `NOVAFABRIC_POSTGRES_DSN` | `postgresql://nova:${NOVA_POSTGRES_PASSWORD}@postgres:5432/nova` | — | The Postgres DSN for server mode (when the backend is `postgres`), `nova db` and `nova migrate-to-postgres`, and the fallback DSN for `nova backup create --profile pg` and `nova restore` of a pg set when `NOVA_DSN` is unset. A capsule delete or purge names this database and the one in `NOVA_DSN` under `not_erased`; with `NOVAFABRIC_PURGE_SHARED_LINEAGE=1` it removes the run's lineage from them (experimental, [details](cli-reference.md#nova-capsule-delete-capsule-id)) |
| `NOVA_WATCHER_BACKEND` | `auto` | `auto` | `CapsuleWatcher` backend: `auto` (watchdog if installed, else polling), `polling`, `watchdog`. Any other value stops `nova serve` at startup (exit 2). An explicit `nova ingest-capsule --backend` wins. |
| `NOVA_WATCHER_INTERVAL` | `2.0` | `2.0` | Poll interval in seconds for `PollingBackend` and `nova ingest-capsule --watch`; must be a finite number > 0. An explicit `--interval` wins. |

> **Why `NOVAFABRIC_EVIDENCE_DIR` matters:** Without it the serve app uses
> `$NOVAFABRIC_HOME/evidence` (`_paths.evidence_dir`) — in the compose stack
> `/data/nova/evidence`, which is on the persistent volume, but is not where the
> testbench export stage writes. The compose file sets `/data/capsules/evidence`
> (inside the capsule volume) so the Evidence tab and the testbench export stage
> share one directory.

### 7.4 Fresh deployment checklist

When deploying to a new host for the first time:

```bash
# 1. Clone and pull
git clone https://github.com/MSKazemi/novafabric.git
cd novafabric
git pull

# 2. Create the data directories on the host
mkdir -p ~/novafabric-data/capsules ~/novafabric-data/nova

# 3. Generate the stack's secrets into deploy/docker/.env (mode 0600, git-ignored;
#    keeps existing values, never prints them). The compose file has no password
#    defaults, so step 4 fails closed until this has run.
make compose-bootstrap

# 4. Start the full stack (builds image, starts postgres + nova-serve)
make dev-up
# prints: the dashboard URL and, separately, the session token

# 5. (Optional) SSH tunnel if running on a remote server
#    Run on your laptop:
ssh -N -L 4321:localhost:4321 <user>@<server> &
open http://localhost:4321/dashboard     # paste the token into the connect form
```

If the dashboard opens but tabs are empty, check:

1. **Runs tab empty** — no capsules in `~/novafabric-data/capsules/` on the host,
   or the `runs_cache` index is stale. Force a full re-index:
   ```bash
   docker compose -f deploy/docker/docker-compose.yml exec nova \
     nova ingest-capsule --all --capsule-dir /data/capsules
   ```
   `nova serve` also adds new and changed capsules on startup, and new ones every 2 s, via `CapsuleWatcher`
   (`NOVA_WATCHER_BACKEND=auto`, `NOVA_WATCHER_INTERVAL=2.0`).
2. **Evidence tab empty** — `NOVAFABRIC_EVIDENCE_DIR` not set or pointing at the
   wrong path. Verify with:
   `docker compose exec nova sh -c 'echo $NOVAFABRIC_EVIDENCE_DIR'`
3. **Container stuck at "waiting for postgres"** — Postgres not running.
   Run `make dev-up` (not `make update`) to bring up the full stack.
4. **`docker compose` refuses to start: "NOVA_POSTGRES_PASSWORD is not set"** —
   run `make compose-bootstrap` first. For a stack whose volumes predate the
   required-secret change, follow
   [Upgrading a stack created before this change](installation.md#upgrading-a-stack-created-before-this-change)
   instead: the Postgres volume keeps the password it was initialised with.
5. **`make dev-up` ends with "does not answer"** — read the last lines of `make dev-logs`:
   - `password authentication failed for user "nova"`: the password in `deploy/docker/.env` is not
     the one the Postgres volume was created with. Put the old one back, or follow the
     link in item 4.
   - `Read-only file system` or `Permission denied` on `/data/nova`: the container user (uid 1000)
     must be able to write `~/novafabric-data/nova` and `~/novafabric-data/capsules`.
6. **The log repeats "database or disk is full"** — the data directory has no space left. The
   container keeps running and its health check stays green, but new runs are not indexed.
   `curl -s http://localhost:4321/readyz` then says `"disk_space": "degraded"`. Free
   space, then restart the container.

### 7.5 Remote access via SSH tunnel

The compose file publishes the dashboard on the host's loopback address only
(`127.0.0.1:4321`). To reach it from another machine, forward the port over SSH:

```bash
# On your laptop
ssh -L 4321:127.0.0.1:4321 <user>@<host>
```

On the host, from the repository checkout, read the session token:

```bash
docker compose -f deploy/docker/docker-compose.yml exec nova \
  sh -c 'cat "$NOVAFABRIC_HOME/.serve-token"'
```

Then open `http://localhost:4321/dashboard` on your laptop and paste the token into
the connect form (not into the address bar). The token is a secret: do not share it.

### 7.6 Deployment mode: dashboard or server (`NOVA_MODE`)

**Status: works today.** The bundled entrypoint runs one of two processes,
selected by `NOVA_MODE`:

| `NOVA_MODE` | Runs | Auth |
|---|---|---|
| `dashboard` *(default)* | `nova serve --experimental --insecure --topology --tv5` — the experimental dashboard over HTTP; the token is in `$NOVAFABRIC_HOME/.serve-token` (`make dev-up` prints it) | Session token only; **put TLS in front of it** and never expose it directly |
| `server` | `nova server start --backend postgres` — the multi-user REST API | On by default (OIDC from the `oidc:` block of a mounted `server.yaml`, else a generated local bearer token; no environment variable configures OIDC sign-in). The entrypoint never passes `--insecure-no-auth` |

Both modes run an Alembic migration first and both expose `/livez`, which is
what the Compose healthcheck probes. Server mode migrates both tracks: the
MetadataStore track first (`nova db upgrade --backend postgres --revision head`),
then the registry track (`nova db upgrade --track registry --backend postgres
--revision ${NOVA_DB_REVISION:-head}`), the one the server's schema-skew guard
checks. Each track keeps its own version table (`alembic_version_metadata` and
`alembic_version`), so neither overwrites the other's stamp; a database an earlier
image stamped `v005` in `alembic_version` has that stamp moved once
([upgrade guide §4b](ops/upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move)).
Dashboard mode migrates the MetadataStore track only (`nova db upgrade --backend
postgres --revision ${NOVA_DB_REVISION:-head}`).

| Variable | Default | Effect |
|---|---|---|
| `NOVA_MODE` | `dashboard` | Selects the process above. Exactly `dashboard` or `server` (lower case, no spaces); any other value makes the entrypoint exit `2` with an error naming it, before it waits for Postgres or runs anything |
| `NOVA_PORT` | `4321` (dashboard) / `7433` (server) | Listen port inside the container. The bundled `docker-compose.yml` uses `4321` in both modes and publishes it, whatever its number, as `127.0.0.1:4321` on the host |
| `NOVA_WORKERS` | `1` | `nova server start --workers N` — uvicorn worker processes (server mode only; needs Postgres). A worker has 60 seconds to start and to answer; one that does not is replaced |
| `NOVA_DB_REVISION` | `head` | Alembic revision to upgrade to. In server mode it pins the registry track (`p0001`…) and the MetadataStore track goes to its head. The server refuses to start when stamped behind head, so pinning below head breaks a server-mode deploy |

With the bundled `docker-compose.yml`, put these variables in `deploy/docker/.env` and run
`make dev-up` again; it prints the token of the selected mode. (Up to v0.122.0 that file did not
pass them on to the container.) The Compose release bundle runs dashboard mode only.

The Helm chart exposes the same switch as `mode: dashboard | server` with
`server.workers` (see `deploy/helm/novafabric/values.yaml`). Unlike the Compose
entrypoint, the chart never adds `--insecure` on its own: `mode: dashboard`
renders only with `serve.insecure: true` plus
`serve.acknowledgeInsecureExposure` (ADR-0230), and `helm template` refuses
otherwise rather than produce a pod that `nova serve` would refuse to start.

---

## 8. Summary and next steps

You now have the operational picture for deploying NovaFabric across every runner:

- **One mechanism.** Local, Docker and SLURM rely on the `sitecustomize.py` hook
  loader on `PYTHONPATH` (§1). The runner's only responsibility is to make the capsule
  directory writable and reachable and to return artifacts to the submit node. The
  Kubernetes runner does not load the hooks yet (§3.4).
- **The single most important SLURM constraint** is that the capsule directory must
  live on a filesystem shared by the submit node and every compute node (§3.3). Get
  this wrong and jobs fail the moment the scheduler places them off the submit node.
- **Wire-level classification is driven by the URL registry** (§4). Private
  inference servers (Ollama, vLLM, TGI, llama.cpp) are captured by adding a
  `host:port` match; an override file **replaces** the vendored default entirely, so
  copy in the entries you still need.
- **Sealing is opt-in** (§5b). Without `novaseal.yaml`, capture is unchanged; with
  it, `nova verify` proves signature, timestamp, and Merkle-log integrity.

### Suggested first-run checklist

1. `pip install novafabric` (or `uv pip install novafabric`) on Python 3.12+.
2. Capture a local run: `nova capture python my_agent.py`.
3. Validate it: `nova validate ~/.novafabric/capsules/<run-id>/`.
4. Confirm wire capture fired: check that `metadata.wire_capture_hooks` in
   `capsule.yaml` names your SDK and that `model-calls.jsonl` is non-empty; if not, see §5 "model-calls.jsonl is empty or missing".
5. For SLURM, verify the compute-node environment can `import novafabric` and
   that the capsule directory is on shared storage before scaling out. With
   `--runner kubernetes` there are no model or tool calls to confirm (§3.4).

### Where to go next

| If you want to… | See |
|-----------------|-----|
| Look up any command, flag, or default | [docs/cli-reference.md](cli-reference.md) |
| Configure signing in depth (profiles, KMS, air-gap) | [docs/novaseal-configuration.md](novaseal-configuration.md) |
| Understand SLURM validation history | [v0.6.12 release notes](releases/v0.6.12.md) |
| Contribute code or run the test suite | [CONTRIBUTING.md](../CONTRIBUTING.md) |
| Request an unsupported capability (§6) | [RFC process](./governance/rfc-process.md) |

For anything listed in §6 "What is not supported yet," do not build production
workflows against it — open an issue or follow the RFC process instead.
