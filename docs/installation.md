# Installation options and software stack

NovaFabric has **one Python package** with optional extras and optional external
services. You do **not** need to install every database, broker or cluster
component to capture, replay, diff, trace lineage or verify evidence.

**Start with the local installation unless you have a demonstrated need for
shared access or distributed collection.** The Run Capsule is the source of
execution evidence; metadata and graph indexes do not replace it. The only
top-level interchange formats are the **Run Capsule** and **Evidence Bundle**.

This is a **deployment guide, not a commercial edition list**: all five
user-facing profiles below use the same Apache-2.0 project and underlying
formats. They map onto the Local / Server / Cluster architecture described in
[deployment topologies](architecture/deployment-topologies.md). Maturity labels
describe the current implementation, not a production SLA or certification.

## Choose an installation profile

**In a hurry?** Choose Light for a terminal workflow, Desktop to inspect
the same capsules in a browser, or Team for a shared REST API. Choose
Enterprise controls only when your policies require them, and Factory
collection only when you need to move evidence off many compute nodes.

For tested platforms, published artifacts and CI coverage, see the
[deployment compatibility matrix](ops/deployment-matrix.md). For ordered
installation, release verification, backup, upgrade and recovery steps,
use the [operator playbook](ops/playbook.md). This page explains which
components to choose; those guides remain the detailed operational references.

| Profile | Best for | Python install | Storage and external services | Maturity |
|---|---|---|---|---|
| **Light (CLI)** | Individual developers, researchers, CI | `pip install novafabric` | Local filesystem + Python's SQLite; **no external service** | **works today** (beta) |
| **Desktop (CLI + dashboard)** | Local inspection and demonstrations | `pip install 'novafabric[serve]'` | Same local files and SQLite; local web server, no separate DB | Core **works today**; dashboard **experimental** |
| **Team (shared server)** | A single organization's shared API | `pip install 'novafabric[server]'` | Server filesystem for capsules and the SQLite registry; PostgreSQL opt-in ([what is stored where](ops/server-deployment.md#what-is-stored-where)) | **experimental**, single-tenant |
| **Enterprise / regulated** | Teams needing identity, signing, retention and policy checks | `novafabric[server]` plus selected extras | PostgreSQL, authenticated/TLS server, optional signing, WORM store and policy services | **experimental**; not a validated enterprise product |
| **Factory (HPC / clusters)** | Many independent capture nodes | Core on capture nodes; optional scale/collector integrations | Node spools, separate Go forwarder, NATS JetStream, downstream indexes and optional object storage | **experimental**, partial; no single-command install (see the Factory section below) |

**These are five user-facing profiles across three deployment topologies**, not
five separate binaries: Desktop is a local-mode option; Enterprise adds regulated controls to
the server tier. Factory extends collection for cluster workloads. A higher
profile must never force an external dependency into Light mode.

**What is not automatically installed:** PostgreSQL, ClickHouse, JanusGraph,
NATS, Kafka, a model-serving stack, Kubernetes or a cloud account. Installing
a Python *extra* adds Python packages; it does **not** provision a database
server, object-store bucket, identity provider or message broker.

### Component requirements at a glance

| Component | Light | Desktop | Team | Enterprise | Factory |
|---|---|---|---|---|---|
| Python 3.12+ and base package | Required | Required | Required | Required | Required on capture nodes |
| Filesystem for Run Capsules | Required | Required | Required | Required for live server | Required on capture nodes |
| SQLite (in Python) | Default | Default | Local registry/index | Local registry/index | Local indexes as needed |
| `[serve]` extra / local browser UI | Optional | Required | Optional, separate process | Optional, separate process | Optional |
| `[server]` extra / REST API | — | — | Required on API host | Required on API host | Optional shared API |
| PostgreSQL service | — | — | Opt-in; needed for more than one worker | Opt-in | If using a shared Postgres API |
| Authentication and TLS | OS permissions | Local token | Auth required; TLS for remote access | TLS + managed identity recommended | Site-specific; secure every remote hop |
| Evidence Bundle signing (local ed25519 key) | Optional | Optional | Optional | Select per evidence policy | Select per evidence policy |
| NovaSeal capsule sealing | Optional | Optional | Optional | Select per evidence policy | Select per evidence policy |
| WORM store, external TSA or cloud KMS | — | — | Optional | Select per evidence policy | Optional |
| OPA policy evaluation | Optional | Optional | Optional | Select per evidence policy | Optional |
| Node spool, Go forwarder, NATS JetStream | — | — | — | Optional for cluster collection | For the experimental spool-forwarding path |
| Additional analytics / graph databases | Optional embedded query | Embedded libraries via `[serve]` | Optional | Optional | Select and measure before adding |
| Docker / Helm / SLURM / Kubernetes | Only if the workload uses them | Only if needed | Choose a deployment method | Choose a deployment method | Site-specific scheduler and deployment tools |

“Required” applies to the selected profile, not to all NovaFabric users;
“—” means the component is not part of that profile's minimum install.
The table is a configuration guide, not a claim that every combination
has been tested. Python extras install client libraries, not their remote
services. In particular, `[serve]` includes DuckDB, PyArrow and
python-louvain for the dashboard; no DuckDB server is needed.

Maturity: the local capture, validation and forensic replay of the Light
profile, and Evidence Bundle export signed with a local key, **work today**. The local dashboard (`nova serve`), the `[server]`
REST API, NovaSeal signing, WORM/TSA/KMS backends and cluster collection are
**experimental**. The [deployment compatibility matrix](ops/deployment-matrix.md)
lists what CI exercises; a component it does not list is not CI-verified.

The `[all]` extra is an aggregate convenience for Python dependencies, not
an Enterprise or Factory installer. It excludes the cloud WORM (`worm-*`) and
cloud KMS (`seal-aws`, `seal-azure`, `seal-gcp`) extras and the agent-framework
extras (`openai-agents`, `google-adk`, `bedrock-agentcore`, `a2a`), and it does
not provision infrastructure. Prefer the
narrow extras required by the features you actually use.

### Where to install the components

- **Agent / CI / compute node:** install the core package in the appropriate
  Python environment and provide a writable capsule directory. The workload's
  own dependencies are separate. No central database driver, UI or message
  broker needs to be installed on a basic capture node.
- **Developer workstation:** add `[serve]` only if local browser inspection
  is useful (the dashboard is **experimental**). A packaged dashboard needs
  neither a Node.js nor a Go toolchain.
- **Shared API host:** install `[server]` and provision durable filesystem
  storage. Configure PostgreSQL if selected. The API does not include the
  browser dashboard; `nova serve` is a separate experimental service and
  should not be exposed as an enterprise console simply by opening its port.
- **Cluster services:** deploy the Go spool forwarder and NATS only for
  the experimental cluster collection path; consumers write selected indexes
  off the compute nodes. The server ingestion path remains separate.

See the [support policy](support-policy.md) for runtime compatibility.
Python 3.12+ is the declared requirement; CI evidence is for Python 3.12 on
Linux x86_64 and PostgreSQL 16. Do not equate the declared Python range
with tested combinations. macOS is best-effort; see the compatibility
matrix for unverified architectures and platforms.

**Changing profiles:** Light and Desktop can use the same local home and
capsules; installing the dashboard extra does not require migrating a database.
Moving to a shared server (**experimental**) changes where you keep and access your data, so
back up first and use the explicit migration procedures in the server guide.
A cluster collector is an independent opt-in path, not a prerequisite for
replaying a capsule captured on a cluster.

## Light: install the CLI (works today)

Prerequisites: **Python 3.12+**, `pip` or `uv`, and a writable directory.
SQLite is provided by Python, so there is no SQLite server to install.
Create an isolated Python environment rather than modifying the system
Python. For example, on Linux, in a new project directory (on Debian or
Ubuntu, `venv` needs the `python3-venv` package):

```bash
python3 -m venv .nova-venv
. .nova-venv/bin/activate
python -m pip install novafabric
nova --version
nova doctor --check-extras
```

Prefer the latest supported tagged release, as described in the
[support policy](support-policy.md). An isolated CLI-only installation
via `uv tool install novafabric` or `pipx install novafabric` is another
option; see [Getting Started](getting-started.md#adding-an-extra-later). Fetching packages from PyPI needs
network access at installation time; an [offline wheelhouse](ops/air-gapped-install.md)
avoids that dependency at the installation site.

**First-run check — no agent framework, paid API or model server needed.**
In a fresh evaluation environment, with `NOVAFABRIC_HOME` and
`NOVAFABRIC_CAPSULE_DIR` unset, run the following command inside the activated
environment above. The workload is the `python` on your `PATH`; use `python3`
if `python` is not there, for example after a `uv tool install`. If the workload
command is not on `PATH`, capture prints `Workload never started`, still writes
a capsule marked as failed, and exits 127.

```bash
nova capture python -c "print('hello from nova')"
```

Capture prints `✓ Capsule written: <directory>  (run_id=<id>)`. `nova validate`,
`nova replay` and `nova verify` accept either the directory or the run ID. The run ID is
shorter to copy:

```bash
RUN=01HXAY7M5JZ8R7K4P9DPBYK2WX   # replace with the run_id capture printed
nova validate "$RUN"
nova replay "$RUN" --mode forensic
```

Successful capture, validation and forensic replay check the local evidence
workflow, not model replay fidelity, a cryptographic signature or production
readiness. Missing optional extras in the doctor's report are expected in
Light mode; do not install them all to make the report complete. If you also
run `nova doctor --check-storage`, a new local home reports `Migrations pending`.
Local capture, validation and replay do not need that step: the local SQLite
stores create their own tables on first use (see the
[operator playbook's install checks](ops/playbook.md#4-check-the-install)).
`nova db upgrade` needs the `[server]` extra; without it, it exits 2 with an
install hint and touches no database.

The [Getting Started tutorial](getting-started.md) continues through diff,
lineage and Evidence Bundle export, including bundle signing with a local
key. Use the operator playbook for a more comprehensive smoke test in a
throwaway home, isolated from existing capsules and signing keys.

Defaults:

- Capsules: `~/.novafabric/capsules/<run-id>/`
- Local registry / lineage index: `~/.novafabric/registry.db` (SQLite)
- MetadataStore SQLite, when used: `~/.novafabric/metadata.db`
- Override the base directory with `NOVAFABRIC_HOME`; explicit
  `NOVAFABRIC_CAPSULE_DIR`, `NOVAFABRIC_DB_PATH` and
  `NOVAFABRIC_METADATA_DB_PATH` overrides take precedence for those stores.
  The registry and MetadataStore are different databases. See
  [architecture](architecture.md#schema-migrations) for their two migration tracks.

The **core workflow requires no server or internet connection**. Your
captured *application* may still require network access or an LLM API key;
NovaFabric does not supply an LLM. Local cryptographic sealing is opt-in.

## Desktop: local dashboard (experimental)

```bash
python -m pip install 'novafabric[serve]'
nova serve --experimental
```

The experimental local dashboard starts on `127.0.0.1:4321` by default and
uses the local capsules and registry. Its frontend is bundled with the
installed wheel: **Node.js is needed to develop/build the UI, not to use
the installed dashboard**.

The dashboard is **not read-only**: some operations can modify or delete
evidence. Keep it bound to loopback for local use and protect its access
token. Do not expose it to the internet as a convenient substitute for
a hardened server. See [Dashboard](dashboard.md).

## Team: shared REST API (experimental)

```bash
python -m pip install 'novafabric[server]'
nova server start
```

This launches the experimental API on `127.0.0.1:7433` by default. Without
a configured identity provider, it uses local bearer-token authentication.
The default backend is SQLite; **PostgreSQL is an opt-in external service**, needed
for more than one worker process.
Install `[serve]` separately only if you also need local dashboard inspection.
The Team server is a REST API, not a replacement for `nova serve`.

**PostgreSQL does not replace the local state.** With the Postgres backend, the
API still keeps runs, assets, lineage, API keys and roles in the SQLite
`registry.db`, and the capsule bytes in a filesystem directory; an upload adds no
row to PostgreSQL ([what is stored where](ops/server-deployment.md#what-is-stored-where)).
Keep the data directory durable and include it in your recovery plan, with
PostgreSQL if you use it.
See [Deployment topologies](architecture/deployment-topologies.md#server-mode-experimental).

For PostgreSQL, first provision a database securely and configure the server
process environment with `NOVAFABRIC_POSTGRES_DSN`,
`NOVAFABRIC_METADATA_DSN` and
`NOVAFABRIC_METADATA_BACKEND=postgres`. Do not put passwords or signing
keys in the server YAML or paste credentials into documentation.

After configuring the connection and before starting the server:

```bash
nova db upgrade --track registry --backend postgres
nova db upgrade --backend postgres
nova server start --backend postgres
```

These commands are **not** a one-command production installer: database
provisioning, auth, TLS, persistent filesystem storage, backups and recovery
remain operator responsibilities. Configure access through TLS and an
appropriate identity provider or protected local token. The current server
is **single-tenant** for normal operation; the explicit unsafe shared-store
acknowledgement (`--i-accept-shared-capsule-store`) does not establish tenant
isolation. Run a single writer.
`--workers N` requires PostgreSQL, still shares the SQLite runs-cache in
`registry.db`, and is **not** high availability.

Follow [Server Deployment](ops/server-deployment.md) for the exact
configuration and migration sequence, [Server Administration](ops/server-admin-guide.md)
for security/operations, and [Sizing](ops/sizing-guide.md) for capacity estimates.

## Docker Compose stack: first run

The bundled stack in `deploy/docker/docker-compose.yml` (default profile:
PostgreSQL + the experimental dashboard; `prod` and `age` profiles add more
services) has **no password defaults**. Every credential is a required
variable written as `${VAR:?message}`, so until it is set, `docker compose`,
`docker compose config` and every `make *-up` target stop with an
interpolation error that carries this message:

```text
NOVA_POSTGRES_PASSWORD is not set - run python3 scripts/compose_bootstrap.py first (docs/installation.md)
```

Run the bootstrap script once, from the repository root, before the first
`up` (works today; Python 3 standard library only, no Docker needed):

```bash
python3 scripts/compose_bootstrap.py          # or: make compose-bootstrap
python3 scripts/compose_bootstrap.py --check  # exit 0 = every secret set, file is 0600
DATA="${NOVA_DATA_DIR:-$HOME/novafabric-data}"
mkdir -p "$DATA/capsules" "$DATA/nova"        # before the first up, or Docker creates them as root
# only if `id -u` is not 1000:  sudo chown -R 1000:1000 "$DATA/capsules" "$DATA/nova"
make dev-up                                   # or: make prod-up / make age-up
```

The containers run as uid 1000. Without the two directories, Docker creates them
owned by root, `nova` restarts with `Permission denied` on `/data/nova`, and
`make dev-up` fails.

To record a first run that the dashboard shows:

```bash
docker compose -f deploy/docker/docker-compose.yml exec -T nova \
  nova capture python -c 'print(1)'
```

It goes to `/data/capsules`, the store the dashboard reads. Up to v0.122.0, add
`-o /data/capsules`: without it the capture went to `/data/nova/capsules`, which the
dashboard does not list. To list runs recorded that way, see the
[upgrade guide](ops/upgrade-guide.md#53-two-capsule-stores-on-one-data-volume).

What the script does:

- writes `NOVA_POSTGRES_PASSWORD`, `NOVA_CLICKHOUSE_PASSWORD`,
  `NOVA_AGE_PASSWORD` and `NOVA_NATS_PASSWORD` as random 256-bit hex values (the
  NATS one with a leading `n`, so the server reads it as text) into `deploy/docker/.env`,
  the file Compose reads automatically for this compose file. The file is
  git-ignored, excluded from the Docker build context (`.dockerignore`), and
  created with mode `0600` (an existing file is tightened to `0600`);
- generates all four even if you only use the default profile: the always-on
  `nova` service references the PostgreSQL and ClickHouse secrets, and Compose
  can resolve variables for services outside the active profile too;
- **never overwrites a value that is already set** and **never prints a
  value**: it reports variable names only, so re-running it is safe;
- refuses to write through a symlink.

A variable exported in your shell overrides the file, so a secrets manager can
inject the four variables instead of the script. `docker compose config`
prints the resolved values, so treat its output as secret.

### Preflight before `docker compose up` (experimental)

`scripts/compose_preflight.py` checks the host and the stack's configuration
before you start it, and changes nothing (Python 3 standard library only, so
it runs on a host with nothing else installed):

```bash
python3 scripts/compose_preflight.py                  # default profile (or: make compose-preflight)
python3 scripts/compose_preflight.py --profile prod   # the services make prod-up starts
python3 scripts/compose_preflight.py --json           # machine-readable
python3 scripts/compose_preflight.py --backup-dir /srv/novafabric-backups  # also check backups
```

It prints one line per check, **PASS**, **WARN**, **FAIL** or **SKIP**, with a
one-line `fix:` under anything that needs one, and exits **1** only if a check
FAILs (WARN and SKIP exit 0):

| Check | FAIL when | WARN when |
|---|---|---|
| `docker`, `docker-daemon`, `compose` | no `docker` CLI; `docker info` fails or reports Windows containers; no Compose v2 plugin (`docker compose`) | `docker info` answers in an unexpected format |
| `host-arch` | the host is not amd64 or arm64 (the platforms the image is published for) | |
| `compose-file` | missing, unreadable, or an unrendered bundle template | |
| `env-file` | the `.env` Compose reads is a symlink, not a regular file, unreadable, readable by group or others, or has a line Compose cannot parse (reported by line number, never quoted) | it does not exist |
| `secret:<NAME>` | a required `${NAME:?...}` variable is unset or empty, or holds a placeholder or one of the old demonstration passwords | shorter than 16 characters, or contains characters (`@ : / ? # %` …) that break the DSN the compose file builds from it |
| `port:<ip>:<port>` | something already accepts connections on a port an active service publishes | the port is published on every interface instead of `127.0.0.1`, cannot be probed, or uses a form the check cannot read |
| `image:<service>` | | pinned by tag only, `latest` or no tag (a service built from this source tree passes) |
| `auth-tls:<service>` (each NovaFabric service) | `NOVA_MODE=server` with `NOVAFABRIC_SERVER_INSECURE_NO_AUTH` set and no `NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC` (the server refuses to start), or with both set and a port published beyond loopback; TLS half-configured (dashboard mode: only one of `NOVA_TLS_CERT_PATH` / `NOVA_TLS_KEY_PATH`; server mode: `NOVA_TLS_ENABLED` without both); a `NOVA_MODE` other than exactly `dashboard` or `server` (unset or empty means `dashboard`; compared as is, with no trimming or case folding, because the image's entrypoint exits `2` on any other value) | plain HTTP published beyond loopback (the bearer token crosses the network in clear text); authentication disabled on loopback; certificate paths in server mode without `NOVA_TLS_ENABLED`; `NOVAFABRIC_SERVER_*` auth settings in dashboard mode, where they do nothing; a setting, port or shared `network_mode` it cannot resolve; an `environment:` form it does not read (merge keys, anchors, block scalars); an `env_file:` it does not read. `network_mode: host` counts as published beyond loopback. It reads the service's `environment:` only (not a mounted server config file, where OIDC would make the no-auth setting moot), never prints a value, and does not check that certificate files exist inside the container |
| `data-dir` | `capsules/` or `nova/` is missing under `NOVA_DATA_DIR` (default `$HOME/novafabric-data`): Docker would create it owned by root, and the container user (uid 1000) could not write it | uid 1000 may not be able to write it (expected under rootless Docker or user-namespace remapping) |
| `disk:data`, `disk:docker-root`, `disk:backup` | under 1 GiB free | under `--min-free-gib` (default 5) free |
| `backup` (only with `--backup-dir`; otherwise SKIP) | the directory does not exist or is not a directory (it is never created) | it holds no backup file yet (`*.tar.gz`, `*.tgz`, `*.dump`, `*.sql`, `*.sql.gz`, the names [Backup & restore](ops/backup-restore.md) writes; subdirectories, symlinks and empty files are not counted), its newest one is older than `--max-backup-age-days` (default 7) or dated in the future, or this user cannot write the directory. File names are printed escaped |

Values come from where Compose reads them: the `.env` next to the compose
file (`--env-file` to name another), with a variable in your shell taking
precedence; profiles from `--profile`, else `COMPOSE_PROFILES`. The `.env`
file is parsed with Compose's own rules (Docker docs, "Syntax for environment
files"): an unquoted value ends at ` #`, a quoted value keeps its `#`, an
`export` prefix and `KEY: value` are accepted, and unquoted and double-quoted
values are interpolated. A secret whose value refers to a variable the
preflight cannot resolve is a WARN (not checked).

**Read-only and offline.** It never writes, creates, `chmod`s or deletes a
file, never starts, stops or pulls anything, and never runs
`docker compose config` (which prints secrets). The only commands it runs are
`docker info` and `docker compose version`, against the local daemon. A port
check is one TCP connect to the published address (loopback for `0.0.0.0` /
`::`), closed at once; no host name is resolved and no registry is contacted,
so it cannot tell whether an image exists upstream. Secrets are reported by
name, source and length, never by value.

Limits: it reads the compose file as text and understands the block style the
two NovaFabric compose files use (short-form `ports:` entries, `image:`,
`build:`, `profiles:`), reporting anything else as WARN rather than guessing.
A port in use by this stack itself (already running) is reported as a FAIL.
It reports on authentication, TLS posture and backups (the `auth-tls` and
`backup` rows above) but never sets any of them up or changes them: the
stack's dashboard listens on `127.0.0.1` only and has no TLS of its own. For
`image:<service>` it checks only that each image is pinned by digest; it does
not verify a signature, which `verify-release.yml` does on the published
bundle.

### Container hardening (works today)

Both Compose stacks (this one and the [release bundle](#compose-release-bundle-experimental))
run PostgreSQL and the `nova` dashboard with:

- **PostgreSQL on an internal network only** (`backend`, `internal: true`): no
  published port and no route out of the host. `nova` (and PgBouncer in the
  `prod` profile) join it; the ClickHouse, NATS, Kafka and JanusGraph services
  of the `prod` profile do not.
- **A read-only root filesystem.** `nova` writes only to its volumes
  (`/data/capsules`, `/data/nova`, `/data/kuzu`) and a small `/tmp` tmpfs. The
  audit log, signing keyring, saved dashboard views and `TMPDIR` (evidence
  bundles being verified, up to 1 GiB) are set to paths under `/data/nova`;
  PostgreSQL to its data volume and tmpfs mounts for `/var/run/postgresql` and
  `/tmp`.
- **Every Linux capability dropped and `no-new-privileges`.** PostgreSQL adds
  back only `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID`, which its
  entrypoint needs to hand the data directory to the `postgres` user.

`tests/deploy/test_compose_hardening.py` keeps both files to this. The release
bundle with these settings passes the [deployment smoke](#compose-release-bundle-experimental),
which also fails on a read-only-filesystem error in the logs.

The source tree's optional services (`prod` and `age` profiles) also drop every
capability and run with `no-new-privileges`. ClickHouse, NATS, PgBouncer,
JanusGraph and AGE run on a read-only root filesystem with tmpfs mounts for what
their entrypoints write (ClickHouse's generated user and logging files,
PgBouncer's and JanusGraph's generated config, logs, `/tmp`). ClickHouse logs to
the console at `information` level instead of files at `trace`, so
`docker compose logs clickhouse` keeps its logs across restarts, and Docker keeps
at most 3 × 10 MB of them; its entrypoint prints `Not found: logger.log` and
`Not found: logger.errorlog` once at start, which is harmless. Kafka keeps a writable root, because its image writes its final config
next to files it ships in `/opt/kafka/config`; it runs as the image's non-root
user. Only ClickHouse and AGE add capabilities back: the PostgreSQL set above
for AGE, and that set plus `KILL` for ClickHouse, whose entrypoint stops its own
init server. CI starts these services in `compose-services.yml` (on pull
requests and pushes that change the Compose file, weekly, and by hand) with
`scripts/compose_services_smoke.py`. On fresh volumes, and again after the containers are
removed and created again, it checks that each container is healthy and hardened as described here
(read-only root except Kafka, all capabilities dropped bar the sets above,
`no-new-privileges`, ports on `127.0.0.1` only, each answering its protocol from the host).
It also checks that PgBouncer refuses
a wrong password. A row written through PgBouncer, a ClickHouse row, an AGE graph and a
Kafka message must survive the restart, and no service may log a secret or a permission
error. NATS and JanusGraph are checked for health and reachability only. Before
that job, the services were checked by hand with clients on the host too: a ClickHouse
row written over HTTP and JanusGraph's store also survived. You can run the
same smoke on a host where none of this file's container or network names exist (it
refuses one where they do):
`python3 scripts/compose_services_smoke.py --workdir <empty dir>`. Kafka's published `127.0.0.1:9092` now works for
processes on the host (the broker tells them `localhost:9092`); containers use
`kafka:9092`, including any that would otherwise reach the broker through the
host.

In the `prod` profile, PgBouncer now asks for the `nova` password
(`AUTH_TYPE: scram-sha-256`; it accepted any client with `trust` before) and
listens on 6432, the port it publishes and its healthcheck uses. It listened
on the image default 5432 before, so it never became healthy and its port
reached nothing. `deploy/docker/pgbouncer.ini` and `pgbouncer-userlist.txt`,
reference files for a standalone PgBouncer that this service does not read,
still described it as `trust` until 2026-12-10; they now say `scram-sha-256`, and
`tests/deploy/test_compose_hardening.py` refuses the old wording.

The opt-in integration rig `tests/integration/docker-compose.eval.yaml` is a
disposable test fixture, not a deployment path, and does carry a throwaway
password. Since 2026-12-10 it publishes PostgreSQL (15432) and PgBouncer (16432)
on `127.0.0.1` only, as the stacks above do; before, they listened on every
interface. `tests/docs/test_compose_no_literal_secrets.py` checks this statically.
`deploy/hpc/test-cluster/docker-compose.yml` is a test-only NATS leaf-node rig
with no credentials: it publishes on `127.0.0.1` only and does not publish the leaf
node port at all (`tests/deploy/test_hpc_test_cluster_ports.py` checks this).

**NATS in the `prod` profile asks for a password (works today).** The `nats`
service runs `nats:2.14.10-alpine` with `deploy/docker/nats.conf`: one user, `nova`,
with the password `NOVA_NATS_PASSWORD`, and no anonymous client. Before, it ran
`nats:2.10-alpine` without a password. It is still published on
`127.0.0.1:4222` only, over plain TCP: keep it there, and tunnel
(`ssh -L 4222:127.0.0.1:4222 <host>`) rather than publish it. The HTTP monitoring port
`127.0.0.1:8222` needs no password: it answers `/healthz`, `/varz`, `/jsz` and `/connz` to
anyone who can reach the host's loopback (the password is not in the answers), so do not
publish it either. For a hub that other
machines reach, use the TLS hub of [`deploy/hpc/README.md`](../deploy/hpc/README.md).

- `docker compose` now stops with `NOVA_NATS_PASSWORD is not set - run python3
  scripts/compose_bootstrap.py first` until the variable is set, for every profile
  (an empty value stops it too). An existing `.env` needs
  `python3 scripts/compose_bootstrap.py` (adds only the missing secret, keeps the rest,
  mode 0600) before `docker compose` will start any profile. Do not give the variable a
  default (`${NOVA_NATS_PASSWORD:-...}`): an empty value starts the server without a password.
- Point clients at it with the password in the URL:
  `export NOVA_NATS_URL="nats://nova:<NOVA_NATS_PASSWORD>@localhost:4222"` (also for
  `nova lineage consume --nats-url` and `nova kg ingest --nats-url`). A client without it
  gets `Authorization Violation`.
- An existing `nats-data` volume keeps its streams: a store written by 2.10 was
  read by 2.14.10 in place (checked with a stream of 10 messages), but a server
  cannot go back, so take `nats stream backup <stream> <dir>` first if the events matter.
- The password must start with a letter and use only letters, digits, `-` and `_`
  (at least 32): `python3 scripts/compose_bootstrap.py --check` says so if it does
  not, because a value made only of digits stops the server at start.

### Reach the dashboard over TLS (reference, not tested in CI)

The dashboard speaks plain HTTP on `127.0.0.1:4321` and has no TLS of its own.
Keep that binding and either tunnel the port (`ssh -L 4321:localhost:4321
<user>@<host>`) or run a TLS reverse proxy **on the same host**, in front of
the loopback port. A minimal [Caddy](https://caddyserver.com/docs/caddyfile)
site, which obtains and renews the certificate itself and passes WebSockets
and server-sent events through unchanged:

```caddyfile
nova.example.org {
    reverse_proxy 127.0.0.1:4321
}
```

Caddy passes the public `Host` header on, and the dashboard answers only
loopback names until you [list that host](cli-reference.md#allowed-hosts)
(**experimental**); without this step every request is a 403
`host_not_localhost`. For the Compose stack, add the line to
`deploy/docker/.env` (in the release bundle, the `.env` next to `compose.yaml`)
and recreate the service:

```bash
NOVAFABRIC_SERVE_ALLOWED_HOSTS=nova.example.org
```

For a `nova serve` you start yourself, pass `--allowed-host nova.example.org`.
Then open `https://nova.example.org/dashboard/` and paste the token into the connect form (not into
the URL).

The dashboard still requires its session token on every `/api/*` request; the
proxy adds encryption, not identity. To restrict who can reach it at all, add
an authenticating layer (`basic_auth`, `forward_auth` to your identity
provider) or allow only your network in the host firewall. Never publish port
4321 on `0.0.0.0` instead.

In this stack the dashboard binds `0.0.0.0` inside its container, so the
[comparison limits](api-reference.md#long-runs-paging-and-the-comparison-limits) on the Diff tab are
on whatever the proxy sends. To raise them, add `NOVA_SERVE_MAX_DIFF_BYTES`
(and the other `NOVA_SERVE_MAX_DIFF_*` variables you need) to the `nova` service's `environment:`.
For a `nova serve` you run on loopback outside a container:
if the proxy runs on the same host, does not add a forwarding header and no host is listed, set the [diff caps](api-reference.md#long-runs-paging-and-the-comparison-limits) explicitly (the `--max-diff-*` options or their `NOVA_SERVE_MAX_DIFF_*` variables), because the server then treats requests as local.

### Upgrading a stack created before this change

Earlier versions hardcoded the demo passwords `nova` (PostgreSQL, AGE) and
`novapass` (ClickHouse). The PostgreSQL and AGE images apply their password
variable **only when the data volume is first initialised**, so your existing
`pg-data` / `age-data` volumes still expect the old value. Generating a new
one would lock the dashboard out of its own database. Do this instead, and
never use `docker compose down -v`, which deletes the volumes:

1. Before running the script, put the passwords your volumes actually use into
   `deploy/docker/.env`, e.g. `NOVA_POSTGRES_PASSWORD=nova`, plus
   `NOVA_AGE_PASSWORD=nova` if you use the `age` profile.
2. Run `python3 scripts/compose_bootstrap.py`. It keeps those values,
   generates only the missing ones, and warns that a demo value is still in
   use. `--check` keeps failing until you rotate it.
3. Start the stack as before (`make dev-up`), then rotate deliberately. For
   PostgreSQL, set a new password inside the database (psql prompts for it
   and does not echo it):

   ```bash
   docker compose -f deploy/docker/docker-compose.yml exec postgres \
     psql --username=nova --dbname=nova --command='\password nova'
   ```

4. Put the same value into `NOVA_POSTGRES_PASSWORD` in `deploy/docker/.env`,
   then recreate the services that connect with it:
   `docker compose -f deploy/docker/docker-compose.yml up -d --force-recreate nova`
   (add `--profile prod` and `pgbouncer` if you run the `prod` profile).
5. Repeat for AGE (`exec age psql --username=nova --dbname=nova_lineage --command='\password nova'`)
   if you use it. ClickHouse takes its user from the container environment;
   after changing `NOVA_CLICKHOUSE_PASSWORD`, recreate `clickhouse` and `nova`
   and confirm the new password works with `clickhouse-client` (this path was
   not exercised as part of this change).

## Compose release bundle (experimental)

**Status: experimental.** A versioned, single-host bundle for running
PostgreSQL and the experimental dashboard from the published image, without
the source tree or a local build.

**Download it from the release (experimental).** After a release is published, the
daily release check builds the bundle from the release tag and pins it to the image
digest it verified. It signs the bundle keyless, as it signs the release manifest, and
attaches it to the GitHub Release as `novafabric-compose-<version>.tar.gz`, with
`novafabric-compose-<version>.tar.gz.sigstore.json`. The first release built with the
script, v0.110.0, gets one once its image is published. Earlier releases have none.
Publishing a release does not build the bundle, so the newest release may not carry it yet.
The check is scheduled for 06:41 UTC, and GitHub often starts it several hours late: expect
to wait up to a day or so, and longer if a run fails.

No GitHub login is needed. The commands below take the newest release that has the
bundle (from the public releases API, which limits anonymous requests per hour), download
it with `curl`, and check the signature before you unpack it (cosign 3.x):

```bash
V=$(curl -fsSL "https://api.github.com/repos/MSKazemi/novafabric/releases?per_page=30" \
  | grep -oE '"name": *"novafabric-compose-[0-9]+\.[0-9]+\.[0-9]+\.tar\.gz"' \
  | head -n 1 | grep -oE '[0-9]+\.[0-9]+\.[0-9]+')
echo "$V"   # empty: no bundle found, stop here
for f in "novafabric-compose-$V.tar.gz" "novafabric-compose-$V.tar.gz.sigstore.json"; do
  curl -fLO "https://github.com/MSKazemi/novafabric/releases/download/v$V/$f"
done
cosign verify-blob "novafabric-compose-$V.tar.gz" \
  --bundle "novafabric-compose-$V.tar.gz.sigstore.json" \
  --certificate-identity https://github.com/MSKazemi/novafabric/.github/workflows/verify-release.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
# The signature proves this workflow signed the file, not which release it is: check the version.
tar -xOzf "novafabric-compose-$V.tar.gz" "novafabric-compose-$V/bundle.json" | grep "\"version\": \"$V\""
```

Before signing, the check reads the bundle's `compose.yaml` itself, on a runner that never ran
the tagged builder. Every `image:` line must be pinned as `name:tag@sha256:<digest>` and must
match `bundle.json`, and the NovaFabric image must be exactly the one the check verified. The
build is reproducible: the same tag and image digest give the same archive, so you can rebuild
it from a source checkout and compare. A maintainer (or you) builds it like
this:

```bash
# V is the release version; run from a checkout of its tag (git checkout "v$V").
python3 scripts/build_compose_bundle.py build --version "$V" \
  --digest ghcr.io/mskazemi/novafabric=sha256:<64 hex> \
  --out dist/
python3 scripts/build_compose_bundle.py check "dist/novafabric-compose-$V.tar.gz"
```

The digests are inputs: the script never looks them up, makes no network
call and runs no Docker command (standard library only). Take the NovaFabric
digest from the release's signed image (`cosign verify` prints it as
`docker-manifest-digest`, see the [Operator playbook](ops/playbook.md)). The
PostgreSQL image is already pinned by tag and digest in the template (the same
reference as `deploy/docker/docker-compose.yml` and the Helm chart, moved by
Dependabot); `--digest postgres=sha256:<64 hex>` replaces it with a digest from
the registry you trust. A `--digests-file` with one `NAME=sha256:<hex>` per
line works too.

The archive holds one directory, `novafabric-compose-<version>/`:

| File | Content |
|---|---|
| `compose.yaml` | Rendered from [`deploy/docker/release/compose.yaml`](../deploy/docker/release/compose.yaml): `postgres` and `nova` (the dashboard), every image as `name:tag@sha256:<digest>`, the dashboard on `127.0.0.1:4321` only, a fixed project name `novafabric` so the volumes keep their names when a newer bundle is unpacked elsewhere, and one required secret, `NOVA_POSTGRES_PASSWORD` |
| `env.example` | The variables the stack reads, with no credential |
| `README.md` | Verify (`sha256sum -c`, optional `cosign verify`), install, dashboard access, upgrade and rollback steps |
| `bundle.json` | Version and pinned image references |
| `SHA256SUMS` | SHA-256 of every other file |
| `compose_preflight.py` | The read-only [Compose preflight](#preflight-before-docker-compose-up-experimental), copied from `scripts/` with mode 0755 |

Compared with the source-tree stack above, the bundle has no `prod` or `age`
profile and no ClickHouse, NATS, Kafka, PgBouncer, JanusGraph or AGE service.
Local SQLite mode is unaffected: `nova capture` on a host still needs no
PostgreSQL.

The build is deterministic: members sorted, a fixed mtime (`SOURCE_DATE_EPOCH`
when set, else 0), uid/gid 0 and a gzip header without name or time, so two
builds from the same inputs are byte-identical. A build fails when an image in
the template has no digest and none is passed. `check` (also run on every build) exits 1 and names
each problem: an image not pinned by tag and digest, or tagged `latest`; a
`build:` section; a port published on anything but `127.0.0.1`; a literal
password in the compose file or in a DSN; a credential value in `env.example`;
a missing, extra or non-regular member; a `compose_preflight.py` that is not
executable; or a `SHA256SUMS` mismatch. It names variables, never their values.

Before `docker compose up`, run the read-only
[Compose preflight](#preflight-before-docker-compose-up-experimental) that
ships in the bundle, from the unpacked bundle directory:

```bash
python3 compose_preflight.py --compose-file compose.yaml
```

It reads `.env` next to that `compose.yaml`. Its disk thresholds (WARN under
5 GiB free, FAIL under 1 GiB) and its secret-length warning (under 16
characters) are heuristics, not measured requirements. It FAILs on the
unrendered template in `deploy/docker/release/`; point it at a built bundle.

Every bundle is deployed on a clean CI runner before it is signed:
[`scripts/compose_bundle_smoke.py`](../scripts/compose_bundle_smoke.py)
follows the bundle README from the archive as shipped. It checks `SHA256SUMS`,
runs the preflight and `docker compose config`, pulls the images and starts
the stack. It checks that the only published port is the dashboard's, on
127.0.0.1, and that `/api/runs` refuses no token and a wrong one but accepts
the token from `/data/nova/.serve-token`. It checks that neither the token
nor the password appears in `docker compose logs`, and that a `nova capture`
sealed after `nova seal init` passes `nova verify` and is listed by the
dashboard. Then it restarts the stack, stops and starts it again, and checks
each time that the logs still hold no secret and that the token, the capsule
and a PostgreSQL row are still there. Releases up to v0.110.0 print the
dashboard URL with its token in the container log (their bundle README says
so), so for them a token in the logs is a `WARN`; from v0.111.0 it
fails the smoke. To run it yourself, on a host with no NovaFabric deployment
(it refuses to start next to a `novafabric` project, needs an empty
`--workdir`, ignores `COMPOSE_*` variables, and removes its own volumes at
the end):

```bash
python3 scripts/compose_bundle_smoke.py novafabric-compose-<version>.tar.gz \
  --workdir /tmp/compose-smoke --sudo-chown
```

With `--upgrade-from <older bundle>` it follows the README's upgrade and
roll-back sections instead (works today; from v0.111.0, the first release after v0.110.0,
`verify-release.yml` runs it before signing a bundle, upgrading from the
previous release's signed bundle):

```bash
python3 scripts/compose_bundle_smoke.py novafabric-compose-<new>.tar.gz \
  --upgrade-from novafabric-compose-<old>.tar.gz --workdir /tmp/compose-upgrade
```

It deploys the old bundle and records a capsule and a PostgreSQL row, takes
the README's `pg_dump` backup, unpacks the new bundle beside it with the old
`.env`, runs its preflight while the old stack still holds the port (only the
port check may fail), stops the old stack and starts the new one. The token,
capsule and row must survive, and the new release must capture and verify.
Then it rolls back and runs the README's restore commands verbatim: a dump of
the current database, a fresh PostgreSQL volume, the two roles the migrations
create, and a single-transaction `pg_restore`. If the old release does not
start on the migrated schema (a `WARN`), the restore is what brings it back.
If it does start, it is checked first and the restore runs after that, so
every run tests the restore. A table created after the backup must be gone
afterwards. The old release must then capture and verify again. A startup error the old release already logged
before the upgrade is a `WARN` (its own defect); any other startup error fails,
as does one in the new release.

Checked live from 0.109.0 to 0.110.0, both bundled from the current template.
The upgrade kept everything. 0.109.0 did not start on the schema 0.110.0 left
(0.110.0 moved the MetadataStore migration stamp to its own table, see the
[upgrade guide](ops/upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move)),
and the restore brought back the token, the capsule, the row, and the roles
and grants. The only failure was 0.110.0's own TV-5 startup error, fixed in
v0.111.0.

## Air-gap release directory (experimental)

**Status: experimental.** For a host with no network access, you can carry
one directory with a NovaFabric wheel or sdist, the Compose release bundle
above, one image archive per image it pins, and a
[release manifest](release-manifest.md), and check all of it offline before
you load or install anything. No release publishes such a directory yet.
`scripts/collect_airgap_release.py` makes one from a published release, with the
dependency wheels
([Air-gapped installation §9](ops/air-gapped-install.md#9-collect-a-published-release-into-one-directory-experimental)).
To assemble one by hand on a connected machine:

```bash
# V as set by the download commands above; run them first, in this directory.
mkdir novafabric-airgap
cp "novafabric-compose-$V.tar.gz" novafabric-airgap/
pip download --no-deps "novafabric==$V" -d novafabric-airgap
# One OCI-layout archive per image the Compose bundle pins. On Docker with the
# containerd image store, `docker save` writes this layout and keeps the registry
# digest; saving by name:tag also records the name. The check below fails if the
# saved digest is not the one the Compose bundle pins.
docker pull "ghcr.io/mskazemi/novafabric:$V"
docker save -o novafabric-airgap/novafabric.oci.tar "ghcr.io/mskazemi/novafabric:$V"
docker pull postgres:16-alpine
docker save -o novafabric-airgap/postgres.oci.tar postgres:16-alpine
python3 scripts/release_manifest.py generate --dir novafabric-airgap \
  --version "$V" --git-sha "$(git rev-parse "v$V^{commit}")" \
  --image ghcr.io/mskazemi/novafabric@sha256:<64 hex> --out release-manifest.json
```

On the isolated host, with `release_manifest.py`, `build_compose_bundle.py`
and `verify_airgap_release.py` in one directory:

```bash
python3 verify_airgap_release.py --manifest release-manifest.json --dir novafabric-airgap/
```

It checks every file against the manifest, re-checks the Compose bundle, and
checks that each image archive holds, by content, a complete platform of the
digest the Compose bundle pins. It exits 0 only when everything matches. The
release manifest is **not signed**, so this detects corruption and mix-ups,
not a directory replaced together with its manifest; to sign the directory
with your own key, wrap it in the signed air-gap tar
([Air-gapped installation §8.5](ops/air-gapped-install.md#85-compose-stack-images-experimental)).
Details, bounds and exit codes:
[Release manifest](release-manifest.md#check-a-complete-air-gap-directory-experimental).
After the check, `docker load -i <archive>` imports each image. Loading the
images and starting the Compose stack without registry access is not tested
yet; the check covers the files only.

## Enterprise / regulated: select controls, not a separate product

This is a **target operating profile**, not a shipping enterprise package (there is
no single extra for it) or an assertion of regulatory certification.

Begin with a securely configured Team server, and enable only the
capabilities your evidence policy requires:

| Requirement | What to configure |
|---|---|
| Authentication / authorization | Server OIDC/JWKS, RBAC and API keys; optional SAML assertion verification (`[saml]` extra, **experimental**, off by default; a verified assertion does not yet create a login session) |
| Cryptographic evidence | Local NovaSeal keys (no extra required for the core path); optional `[sigstore]` or cloud KMS extras |
| Durable retention | Existing WORM adapters: `[worm-s3]`, `[worm-azure]` or `[worm-gcs]`, chosen for your actual storage provider |
| Merkle log on PostgreSQL | Optional `[seal-postgres]` extra and a provisioned database |
| Compliance exports | Optional `[compliance]` extra; exports are **evidence**, not certification |
| Policy gates | Configure the existing policy/OPA integration where appropriate; there is **no current `[policy]` package extra** |
| Operations | TLS, secret management, backup/restore, retention tests, auditability, least privilege and incident response |

Cloud SDK extras add clients; they do not create buckets, WORM policies
or KMS keys. An external RFC 3161 timestamp authority is optional and may
be internal in an air-gapped environment.

Read [NovaSeal configuration](novaseal-configuration.md),
[Backup and restore](ops/backup-restore.md),
[Upgrades](ops/upgrade-guide.md) and
[Air-gapped installation](ops/air-gapped-install.md).

## Factory: HPC and distributed collection (experimental / partial)

Capture remains non-blocking by default. The cluster design keeps database
and graph writes **off compute-node hot paths**:

```mermaid
flowchart LR
    A[AI agent or batch job] --> B[Nova capture]
    B --> C[Local Run Capsule]
    B -. opt-in .-> D[Bounded node spool]
    D --> E[Go spool forwarder]
    E --> F[NATS JetStream]
    F --> G[Optional analytics and lineage consumers]
    C --> H[Local replay, diff, verify and export]
```

The spool, forwarder and NATS consumer paths are **experimental**. The
central server does **not** automatically ingest the cluster event stream:
capsule upload or directory indexing is a separate path. The HPC hub
signing pipeline is **future design** (the `novafabric-hpc-hub` binary is a stub that exits with "not implemented"); fully integrated multi-cluster operation is
**future design**. There is **no production-validated,
single-command Factory installation**.

Use [Operator Guide](operator-guide.md),
[Deployment topologies](architecture/deployment-topologies.md) and
[Cluster-scale migration](ops/cluster-scale-migration.md) when evaluating
HPC/SLURM, Kubernetes and collector components.

## Database, storage and broker inventory

| Component | Role | Required when? |
|---|---|---|
| **SQLite** | Local registry, metadata and lineage | **Light and Desktop default**; built into Python |
| **PostgreSQL** | Metadata and registry schemas; the server's data stays in SQLite today | **Optional**; separately operated |
| **DuckDB** | Embedded derived query / analytics accelerator | Included in `[serve]`; optional `[query]` or `[scale]` for other uses; `nova query` can use SQLite instead |
| **Kuzu** | Optional embedded lineage/graph backend | Optional `[lineage-kuzu]` extra |
| **ClickHouse** | Higher-volume cost and event analytics | Optional external service + `[clickhouse]` client extra |
| **Apache AGE** | Alternative graph backend inside PostgreSQL (**experimental**) | Optional, not an additional default DB |
| **JanusGraph** | Distributed lineage graph backend | Optional external service + `[janusgraph]` client extra |
| **Filesystem** | **Authoritative Run Capsules** | Required for current local and server paths |
| **S3-compatible / cloud object storage** | Backups, retention and experimental capsule object store | Optional; the API server can keep capsules in S3 by opt-in (experimental) |
| **NATS JetStream** | Async delivery from cluster spools | Optional broker for cluster experiments, **not a database** |
| **Kafka / PgBouncer** | Kafka: only a service in the compose `prod` example, with no Kafka integration in `src`; PgBouncer: PostgreSQL connection pooling | Optional advanced services; **not default dependencies** |

Metadata indexes are generally derived and often rebuildable; this is **not**
permission to discard non-rebuildable registry history, Merkle log entries,
original capsules or backups. Consult [Sizing](ops/sizing-guide.md).

## Software stack by layer

| Layer | Current stack |
|---|---|
| AI workload integration | Python SDK hooks, HTTP/MCP proxies, OpenTelemetry GenAI and framework adapters |
| Capture and evidence | Python orchestrator, JSONL/YAML capsule files, JSON Schema, redaction and DSSE signatures |
| Persistence | Local filesystem and SQLite; optional PostgreSQL, graph and analytics backends |
| Replay / query / lineage | Python engines, NetworkX, optional DuckDB and Kuzu |
| API / authentication | FastAPI, Uvicorn, OIDC/JWKS, RBAC |
| Browser interface | Prebuilt Astro + React + TypeScript UI (experimental) |
| Cluster transport | Optional Go spool/forwarder, NATS JetStream and consumers (experimental) |
| Packaging / operations | PyPI extras, Docker Compose, Helm, Kubernetes, SLURM, CI and offline wheel mirroring |

There is **one underlying evidence contract** across these deployment profiles;
do not fork the capsule format for an enterprise or cloud variant.

## Security and production-readiness limits

- **Capsules may contain sensitive model inputs and outputs.** The current
  Python capture hooks can write request messages and model responses to
  `model-calls.jsonl` by default. A redaction proof documents scanning, **not
  a guarantee that every secret or personal datum was removed**. Treat
  capsules as sensitive and review [architecture invariants](architecture.md#design-invariants)
  before capturing production workloads.
- **The shared server serves capsule bytes from a filesystem by default.**
  An opt-in [S3 capsule store](ops/server-deployment.md#s3-capsule-store-experimental)
  (experimental) covers upload, get, list, evidence export and seal verification only.
  Do not claim stateless replicas or automatic failover.
- **Compose's `prod` profile is an advanced integration/example stack**, with
  optional ClickHouse, NATS, Kafka, PgBouncer and JanusGraph. It is **not
  proof that these services are required or that the stack is
  production-safe**. It no longer ships demo passwords (see
  [Docker Compose stack: first run](#docker-compose-stack-first-run)), and its
  PgBouncer service requires the `nova` password (SCRAM), and its containers
  are hardened ([Container hardening](#container-hardening-works-today)), but
  they receive their secrets as environment variables. See
  [Compose source](../deploy/docker/docker-compose.yml).
- **Helm defaults to authenticated server mode**; its bundled PostgreSQL is
  for evaluation. `values-production.yaml` in the chart removes it, takes the
  database password only from an existing Secret, hardens the pod (no Kubernetes
  API token, seccomp `RuntimeDefault`, read-only root filesystem) and adds an
  ingress-only NetworkPolicy; operators still supply TLS, OIDC, the allowed network
  peers, Postgres backups and recovery checks. See
  [Helm deployment](../deploy/helm/novafabric/README.md#production-values).
- Installation does not equal production validation, regulatory compliance
  certification or a managed hosted service.

## Next steps

| Your goal | Read |
|---|---|
| First capture, validate, replay and diff | [Getting Started](getting-started.md) |
| Shared server and PostgreSQL setup | [Server Deployment](ops/server-deployment.md) |
| One Linux host under systemd, with Ansible (experimental) | [Ansible role](../deploy/ansible/README.md) |
| Local browser interface | [Dashboard](dashboard.md) |
| Container, SLURM or Kubernetes capture | [Operator Guide](operator-guide.md) |
| Single-host VM templates (OpenTofu, experimental) | [Infrastructure as code](ops/infrastructure-as-code.md) |
| Offline installation | [Air-gapped installation](ops/air-gapped-install.md), including the signed bundle with a complete wheelhouse and an offline verifier (experimental, §8) |
| Backups, recovery and sizing | [Backup/restore](ops/backup-restore.md) and [Sizing](ops/sizing-guide.md) |
| Architectural maturity and gaps | [Deployment topologies](architecture/deployment-topologies.md) and [Roadmap](../ROADMAP.md) |
| Exact supported Python extras | [`pyproject.toml`](../pyproject.toml) and `nova doctor --check-extras` |
| OS/runtime support, CI evidence and published artifacts | [Deployment compatibility matrix](ops/deployment-matrix.md) and [support policy](support-policy.md) |
| Install verification, upgrade and rollback checklist | [Operator playbook](ops/playbook.md) |
| Diagnosing missing dependencies, storage or authentication | [Troubleshooting](ops/troubleshooting.md) |
