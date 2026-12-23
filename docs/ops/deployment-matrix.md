# Deployment matrix: compatibility, operations and CI evidence

This page compares every deployment path in the repository side by side:
how mature it is, what it needs, which versions CI pins or tests, which
artifacts are published for which OS and architecture, how each path is backed
up and upgraded, and what CI actually runs for it. It is the one compatibility
matrix for NovaFabric. It does not replace the install guide:
[Installation options and software stack](../installation.md) is still the
place to start, and the [operator playbook](playbook.md) holds the numbered
install, back-up, restore, upgrade and roll-back checklists. This page links to
them rather than repeating them.

**How the cells were filled.** Each cell comes from code, a chart or Compose
file, or a GitHub Actions workflow in this repository, read at `main`
`6e7b579c` on 2026-12-02. A cell says **not verified** when nothing in the
repository shows the claim one way or the other. Maturity uses the
documentation labels: **works today**, **experimental**, **planned** (only
with a target in [ROADMAP.md](../../ROADMAP.md)), **future design**. A path
that exists only in an open pull request is marked **in review, PR #N**. It is
not available on `main`.

**"CI exercises"** names the workflow file and job. A test that CI collects
but skips (because it needs a live cluster, Docker Compose or a real SLURM
scheduler) does not count. Those skips are listed as gaps. The trigger, timeout
and permissions of every workflow are in the [CI workflow matrix](../ci.md).
`tests/docs/test_deployment_matrix_references_exist.py` fails when this page
names a workflow file or repository path that does not exist, and skips with
the rows to rewrite when a workflow this page calls "in review" has landed.

## Platform and access

| Path | Maturity | OS / arch / Python | Required external services | Storage backend | Auth options | TLS |
|---|---|---|---|---|---|---|
| **Local CLI** — `pip install novafabric` | **works today** (package classifier `Development Status :: 4 - Beta`) | Python `>=3.12`; pure-Python wheel (`py3-none-any`). The only OS classifier is `POSIX :: Linux`. CI runs Python 3.12 on `ubuntu-24.04` x86_64 only. macOS, Windows, arm64 and Python 3.13+: **not verified** | None | Capsule directories on the local filesystem, plus a SQLite registry (`$NOVAFABRIC_HOME/registry.db`) | None (no listener); OS file permissions | Not applicable (no listener) |
| **Local dashboard** — `novafabric[serve]`, `nova serve --experimental` | **experimental** (the `--experimental` flag is required) | Same as the local CLI. The frontend ships inside the wheel (`src/novafabric/serve/static/`), so Node.js is not needed to run it | None | The same capsule directory and SQLite registry; DuckDB runs in-process for the topology view | A session token with `admin` scope, written to a mode-0600 file; narrower tokens are minted with `POST /api/admin/tokens`. No OIDC | Off by default. `--tls-cert`/`--tls-key` or `NOVA_TLS_CERT_PATH`/`NOVA_TLS_KEY_PATH`. Binds `127.0.0.1:4321` and refuses a non-loopback bind unless `--insecure` is given |
| **Single-host pip server** — `novafabric[server]`, `nova server start` | **experimental**, single-tenant | Same as the local CLI | None for SQLite. Postgres is opt-in; CI tests against Postgres 16 | Capsule directory on the server filesystem; SQLite (default) or Postgres via `--backend postgres` | Local bearer token (default); OIDC/JWKS; API keys (`nova server api-key create`); offline ed25519 tokens (`nova server issue-token`); SAML assertion verification (experimental, partial); SCIM provisioning (off by default); `--insecure-no-auth` as an explicit opt-out | Native listener TLS through the `tls:` block or `NOVA_TLS_ENABLED`/`NOVA_TLS_CERT_PATH`/`NOVA_TLS_KEY_PATH`. It fails closed on a missing file or a group- or world-readable key. A reverse proxy also works |
| **Docker Compose, default profile** — Postgres + `nova serve`, from a source checkout | **experimental** | Image `python:3.12-slim` (pinned by digest). Published for `linux/amd64` and `linux/arm64` on release tags; see [published artifacts](#published-artifacts-and-platforms) | Postgres 16 (`postgres:16-alpine`, pinned by digest). The entrypoint waits for Postgres in **both** modes | Host bind mount `${NOVA_DATA_DIR:-~/novafabric-data}` (capsules + registry), named volumes `pg-data` and `kuzu-data`, metadata in Postgres | Dashboard mode (default): shared `admin` token in the container logs. `NOVA_MODE=server`: server auth as above; OIDC needs a mounted `server.yaml`. Database passwords are required variables with no default (`scripts/compose_bootstrap.py` writes them to `deploy/docker/.env`, mode 0600) | None configured. The dashboard runs with `--insecure` inside the container and is published on host `127.0.0.1:4321` only |
| **Docker Compose, `prod` profile** — adds ClickHouse, NATS, Kafka, PgBouncer, JanusGraph | **experimental** (an integration/example stack) | As the default profile | ClickHouse 24.12, NATS 2.14.10, Kafka 3.9.0, PgBouncer v1.25.2-p0, JanusGraph 1.1.0 (tags in `deploy/docker/docker-compose.yml`, no digests) | As the default profile, plus ClickHouse (cost data) and JanusGraph (lineage) volumes | As the default profile; the ClickHouse password is also a required variable | None configured. Service ports are published on host loopback only |
| **Docker Compose, `age` profile** — standalone Apache AGE | **experimental** | `apache/age:release_PG16_1.6.0` | Starts only the AGE service | Named volume `age-data` | Password from the required `NOVA_AGE_PASSWORD` variable | None configured. Published on host `127.0.0.1:5433` |
| **Compose release bundle** — `scripts/build_compose_bundle.py` (`deploy/docker/release/`) | **experimental**. The script that builds and checks the bundle works; since v0.110.0 `verify-release.yml` builds it, deploys it on a clean runner and attaches it, signed, to the GitHub Release ([installation](../installation.md#compose-release-bundle-experimental)) | The published image, pinned by tag **and** digest at bundle build time; Docker Engine with the Compose v2 plugin | Postgres 16 (`postgres:16-alpine`, digest pinned in the template; a `--digest` at build time replaces it) | As the default profile | As the default profile (dashboard on `127.0.0.1:4321`) | None configured |
| **Helm chart** — `deploy/helm/novafabric` | **experimental** (chart README). `values-production.yaml` is **experimental**; its rendered settings are checked in CI, not installed. Values are checked against `values.schema.json` at render time. Options: `image.digest` (pin by digest; a digest in `tag` as well is refused), an ingress-only `networkPolicy` (off by default, on in `values-production.yaml`; checked by rendering only, enforced only by a CNI that implements NetworkPolicy) and a `podDisruptionBudget` (off by default). No Kubernetes API token is mounted (`serviceAccount.automount: false`) | Image as above. The chart declares no `kubeVersion`. CI installs it into one Kind cluster whose Kubernetes version (1.37.0) is pinned by digest (see [versions](#versions-ci-pins-or-tests)); other Kubernetes versions and managed services: **not verified** | A Kubernetes cluster and a storage class. Postgres is either the bundled single-replica `postgres:16-alpine`, pinned by digest (evaluation only; no default password, so rendering fails until `postgres.auth.password` or `postgres.auth.existingSecret` is set; the pod runs as uid 70 with no capabilities, **experimental**) or an external one (`externalDatabase.*`). An ingress controller if `ingress.enabled` | PVC at `/data` (`ReadWriteOnce`, 5Gi default, 20Gi in `values-production.yaml`) for capsules, SQLite and KuzuDB; Postgres for metadata (bundled PVC 8Gi) | `mode: server` (default): local bearer token at `$NOVAFABRIC_HOME/.server-token`, API keys, OIDC through a `server.yaml` mounted with `extraVolumes`/`extraVolumeMounts`. `mode: dashboard`: shared `admin` token; refuses to render without `serve.insecure` and the acknowledgement value | At the Ingress (`ingress.tls`). Native listener TLS needs certificate files in the pod (`extraVolumes`); **not verified** as a working setup |
| **HPC / SLURM capture** — `nova capture --runner slurm` | **experimental** (ROADMAP v0.6 row). [Deployment topologies](../architecture/deployment-topologies.md) lists the runner as works today; the two pages disagree, and CI tests only mocked submission | Linux submit and compute nodes with `sbatch`, `scontrol` and `sacct`; Python `>=3.12` reachable from compute nodes. ROADMAP records a manual check on SLURM 23.11; other SLURM versions: **not verified** | A SLURM cluster; a filesystem shared by the submit and compute nodes (the runner copies no artifacts); `slurmdbd` for the `sacct` fallback | Capsule directory on the shared filesystem; SQLite registry on the submit side | The scheduler's own; NovaFabric adds none | Not applicable |
| **HPC collector tier** — `collector/` (Go) and `deploy/hpc/` (prolog/epilog, NATS templates, Ansible playbook, test cluster) | **experimental** (ROADMAP.md, Phase 2 collector tier; `deploy/hpc/README.md` still says planned and gives no target). The `novafabric-hpc-hub` binary is a stub that exits "not implemented" (**future design**) | Built with Go 1.27.5 on `ubuntu-24.04` x86_64 only. SLURM `>=22.05`, NATS Server 2.14.10 or later (2.15.3 or later on the 2.15 line) (prerequisites stated in the README); **not verified** on any cluster | SLURM, NATS JetStream, the Go spool forwarder | Node spool (`$NOVAFABRIC_HOME/spool`) → NATS JetStream; the server is not fed from it | **not verified** | **not verified** |
| **Offline install, wheel mirror** — `pip download` / `pip install --no-index` | **works today** (standard Python packaging) | As the local CLI. Wheels must match the target Python and platform | None at install time | As the profile you install | As the profile you install | As the profile you install |
| **Offline install, signed closure bundle** — `scripts/build_airgap_bundle.py` + the stdlib `verify_airgap_bundle.py` shipped inside it | **experimental** ([air-gapped install §8](air-gapped-install.md#8-signed-air-gap-bundle-with-a-complete-wheelhouse-adr-0249)). No release publishes a bundle | Python 3.12 on Linux x86_64 in CI; the verifier needs only the standard library plus `openssl` or `cryptography` | None at install time | As the profile you install | As the profile you install | As the profile you install |
| **Air-gap directory check** — `scripts/verify_airgap_release.py` (release artifacts + Compose bundle + image archives) | **experimental** ([air-gapped install §8.5](air-gapped-install.md#85-compose-stack-images-experimental)) | Python 3 standard library | None | Not applicable | Not applicable | Not applicable |
| **Ansible single-host role** — `deploy/ansible/` | **experimental** ([README](../../deploy/ansible/README.md)) | A controller with `ansible-core` 2.16 or newer (Ansible is GPL-3.0, run as an external tool; NovaFabric does not depend on it). Target: systemd, Python `>=3.12`; written for Ubuntu 24.04 and Debian 13 (Debian package names). A manually started CI job applied it twice to systemd containers of both (2026-12-18, 0.114.0); **not verified** on a real host | None for SQLite. Postgres is yours: the role installs none and takes a DSN from your vault, with no default | `novafabric[server]==<version>` in `/opt/novafabric/venv`; data under `/var/lib/novafabric` (the unit's only writable path). SQLite (default) or your Postgres, where the registry and the MetadataStore share the database | As the single-host pip server. A pinned `novafabric_server_token` must be at least 32 characters; unset, the server generates one | As the single-host pip server (native TLS when both paths are set), or an opt-in nginx TLS reverse proxy on the same host (experimental) |
| **OpenTofu single-host module** — `deploy/iac/modules/novafabric-single-host`, with the AWS EC2 and GCP Compute examples | **experimental**. Validated offline only: never applied by this project, the rendered cloud-init never boot-tested, and no workflow deploys it. OpenTofu is the supported tool; the examples need OpenTofu 1.12 or later (the neutral module's HCL is also compatible with Terraform, which is not tested) | Ubuntu 24.04 LTS (its Python 3.12) on the VM; architecture follows the image you choose. CI validates with OpenTofu 1.13.11 on `ubuntu-24.04` x86_64 | None for SQLite; with `backend = "postgres"` an **existing** Postgres (nothing here creates a database or a password). Applying an example needs your own AWS account or GCP project and creates billed resources | Capsule directory and SQLite registry under `/var/lib/novafabric`, on a dedicated data volume in both examples (separate from the instance; `prevent_destroy` while `keep_disk_on_destroy = true`, the default), or an existing Postgres | As the single-host pip server: local bearer token, or OIDC through the module's `oidc_issuer_url`/`oidc_audience` inputs | None installed. The API binds `127.0.0.1` only; Caddy and nginx examples are written to the host, not enabled. No ingress until CIDRs are named |

## Operations and evidence

| Path | Backup / restore | Upgrade path | What CI actually exercises | Known gaps |
|---|---|---|---|---|
| **Local CLI** | `nova backup create` / `nova backup verify` / `nova restore`, local profile (**experimental**): registry snapshot + capsules + redacted config, DSSE-signed when a local NovaSeal profile exists. Key material never goes into a set | `pip install -U novafabric`, then `nova doctor --check-storage`; pending migrations on a local SQLite home are optional (the stores create their own tables on first use); `nova db upgrade --track registry --backend sqlite` applies them and needs the `[server]` extra. No supported schema downgrade; restore a pre-upgrade backup instead | `ci.yml`: `lint` (CLI `--version`/`--help` smoke), `unit` (6 shards, including `tests/backup/`), `golden-capsule` (wheel built and installed into a clean venv), `capture-overhead-gate`, `seal-latency-gate`. `capture-action.yml` (the composite capture action, success and failure paths). `publish-pypi.yml` on `v*` tags. `backup-restore-drill.yml` `drill` (this build backs up, wipes the host and restores through the real CLI) and `upgrade` (the newest PyPI release backs up, this build restores), on pull requests that touch backup, registry, NovaSeal or capture-finalization code, nightly and on demand | No CI on macOS, Windows, arm64 or Python other than 3.12. Capsules can hold model prompts and responses by default ([installation](../installation.md#security-and-production-readiness-limits)). |
| **Local dashboard** | As the local CLI (same files) | `pip install -U 'novafabric[serve]'`; otherwise as the local CLI | `ci.yml` `unit` (`tests/test_serve_*.py`, `tests/serve/`, `tests/cli/test_serve_printed_urls.py`); `ci.yml` `web` (`ui/dashboard`: type check, vitest, build, gzip bundle budget); `ci.yml` `browser-gates` (Chromium against mocked API responses: DOM, heap and listener budgets, no false verified status, keyboard-only journeys, axe scans, Runs list, shell and the other e2e specs, then a live smoke against a real `nova serve` from a `novafabric[serve]` install; runs on every pull request and push); `nightly-scale-gates.yml` `dashboard-scale` (100K-row SQLite p95 gates) | The browser gates use mocked responses; only the live smoke (8 tests) runs a real `nova serve` (local mode, SQLite registry). Not read-only: the `admin` token can delete runs and erase PII. Single-tenant: `NOVAFABRIC_SERVE_TENANCY=multi` is refused while any store is unsafe |
| **Single-host pip server** | Local profile as above; `nova backup create --profile pg` adds a `pg_dump` member, and `nova restore` restores it with `pg_restore`. Restore needs the Postgres client tools on `PATH` | `pip install -U 'novafabric[server]'` → `nova db upgrade --track registry --backend postgres` → restart the single writer. The server refuses to start on a schema behind or ahead of the package (override: `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1`). Steps: [upgrade guide §3](upgrade-guide.md#3-standard-upgrade--server-mode-postgres). Before starting, `nova doctor --check-server` runs a read-only deployment preflight (**experimental**) | `ci.yml` `unit` (server, auth, RBAC, TLS — including a real HTTPS round trip in `tests/server/test_tls.py` — the pg restore cycle against a testcontainers Postgres, and `tests/cli/test_doctor_server_preflight.py`); `ci.yml` `integration` (Postgres 16 service, `alembic -c alembic-postgres.ini upgrade head`, `tests/integration/`); `metadata_store_security_gate.yml` (RLS checks on Postgres, on metadata-store path changes); `nightly-scale-gates.yml` `postgres-scale` | The package ships no service unit; the OpenTofu single-host module (experimental) and the Ansible role below each write one. `--workers N` is not high availability; one writer only. Capsule bytes are served from the filesystem only; the object store is not wired into server routes. More than one organization is refused unless the operator accepts a shared capsule store |
| **Docker Compose, default profile** | No backup service in the Compose file. `nova backup create` (including `--profile pg`) is in the image, but no workflow runs it against this stack: **not verified** | `docker compose ... up --build -d`; the entrypoint migrates on every start: the `registry` track in server mode (`NOVA_MODE=server`), the `metadata` track in dashboard mode. `scripts/compose_preflight.py` checks the host and the configuration first, read-only (**experimental**) | `release-toolchain.yml` `image-toolchain`: builds the Dockerfile for amd64 without pushing, when `deploy/docker/**`, `pyproject.toml` or `uv.lock` change. `ci.yml` `unit`: static and script checks only (`tests/deploy/test_image_pins.py`, `test_compose_bootstrap.py`, `test_compose_preflight.py`, `test_entrypoint_migrates_the_registry_track.py`, `tests/docs/test_compose_no_literal_secrets.py`, `tests/packaging_metadata/test_dockerfile_nonroot.py`). **Nothing starts the `nova` service with `docker compose up`** (`compose-services.yml` starts this file's `postgres`, with the optional services) | A stack created before the required-secrets change keeps the old password in its volume until you rotate it ([installation](../installation.md)). Teardown: never `docker compose down -v` (it deletes the volumes); this file has no teardown checklist of its own (the release bundle's is under [Operations checklists](#operations-checklists)) |
| **Docker Compose, `prod` profile** | None for ClickHouse, NATS, Kafka or JanusGraph data | As the default profile | `compose-services.yml` `smoke` (pull requests and pushes that change the Compose file, weekly): starts the `prod` and `age` services and checks health, runtime hardening, loopback-only ports, PgBouncer's password check, and that PostgreSQL, ClickHouse, AGE and Kafka data survives removing and recreating the containers (NATS and JanusGraph: health only). Image pins: `tests/deploy/test_image_pins.py`. The `nova` service is not started by this job | No Kafka client in `src/` (Kafka is only a service here). The `nova` service connects to Postgres directly, not through PgBouncer |
| **Docker Compose, `age` profile** | None | Not covered | `ci.yml` `unit`: `tests/deploy/test_compose_profiles.py` (YAML structure), `tests/lineage/test_age_backend.py` (AGE in testcontainers). The live Compose test is opt-in and skipped (`NOVAFABRIC_RUN_DOCKER_COMPOSE_TESTS=1`). `compose-services.yml` `smoke` starts the service with the `prod` services and checks that an AGE graph survives removing and recreating the container | Experimental lineage backend; not part of `prod` |
| **Compose release bundle** | As the default profile | Build a bundle for the new version and start it with the same data directory; **not verified** | `verify-release.yml` `compose` and `compose-smoke` (daily and manual): builds the bundle from the tagged source and, while the release does not carry one yet, deploys it end to end with the published image, then upgrades from the previous release's signed bundle and rolls back when one exists. Only after that smoke passes, and only from `main` (scheduled, or manual with `attach`), is it signed (`.sigstore.json`) and attached to the GitHub Release. `ci.yml` `unit`: `tests/deploy/test_compose_bundle.py` (build and check the bundle, no Docker) | v0.110.0 is the first release that carries a bundle (run 47593601758), so the upgrade-from-previous step has not run against a real release yet. A release's bundle is deployed once, before it is attached; later runs rebuild it and compare it with the attached, signed copy without deploying it |
| **Helm chart** | None in the chart (no CronJob, no Postgres backup). **not verified** | `helm upgrade`; the `migrate` init container runs `nova db upgrade`: the `registry` track in `mode: server`, the `metadata` track in `mode: dashboard`. Crossing v0.102.0 refuses until `upgradeAcknowledged: true`. Keep `replicaCount: 1`. Roll back with `helm rollback` | `helm-kind.yml` `helm-smoke` (pull requests on chart, server, migration and packaging paths; nightly; manual): builds the image from the tree, installs the chart into a throwaway Kind cluster against an external Postgres, smokes `/livez`, `/readyz`, an authenticated `GET /v0/version` and the 401/403 paths, then `helm upgrade`, `helm rollback`, `helm uninstall` (the data PVC must survive) and a reinstall that adopts it, PVC survival and no-secret-in-logs checks (`scripts/helm_kind_smoke.sh`). The same job then installs the newest published chart and image from v0.110.0 up to the tree's version, upgrades it to the tree's chart and rolls back while the database schema is unchanged since that release (`upgrade-from-published`; nightly run 47650367233 upgraded from v0.110.0). `ci.yml` `unit`: `helm template` tests (`tests/deploy/test_secure_by_default_chart.py`, `test_dashboard_mode_starts.py`, `test_chart_migrates_the_registry_track.py`, `test_production_values.py`, `test_chart_hardening_options.py`). `release-toolchain.yml` `chart-toolchain`: `helm lint` + `helm package`. `publish-chart.yml` on `v*` tags: lint, package, and push to GHCR OCI only after `helm-kind.yml` passes for the tag | The Kind job does not install `values-production.yaml` (workflow header). One Kind cluster, amd64 only. The bundled Postgres is for evaluation only. `helm uninstall` keeps both PVCs by default; the kind smoke checks this for the data PVC only (it runs with an external Postgres) |
| **HPC / SLURM capture** | As the local CLI, on the submit host. **not verified** on a cluster | As the local CLI; the environment must be visible from the compute nodes | `ci.yml` `unit`: `tests/test_runners_slurm.py` with mocked `sbatch`/`sacct`; `tests/test_example_hpc_slurm_job.py` (no-scheduler path). The live SLURM test is opt-in (`NOVAFABRIC_TEST_LIVE_SLURM=1`) and skipped (outside CI, `make test-live-slurm` runs it on the experimental container test bed in `deploy/hpc/slurm-testbed/`); `nightly-scale-gates.yml` states live SLURM is still out of scope there too | No live-scheduler run in CI. The capsule does not yet record the SLURM node list (ROADMAP). LSF and PBS runners are experimental and are not covered by this row |
| **HPC collector tier** | **not verified** | **not verified** | `collector-ci.yml` (Go vet, govulncheck, `go test -race`, event-envelope corpus, build, licence check) when `collector/**` or `deploy/**` change. Its `Build Artifacts` job also builds the OpenTelemetry Collector Builder (OCB) distribution and runs `collector/scripts/ocb-smoke.sh` (an OTLP → debug pipeline). It runs `novafabric-hpc-hub --help` only. No SLURM or NATS cluster test | Hub signing is not implemented. No collector binary or image is published. The cluster event stream does not feed the server |
| **Offline install** (wheel mirror and closure bundle) | As the profile you install | Mirror the new wheels (or build a new bundle), then upgrade as the profile you install | `airgap-bundle.yml` `core-bundle` (pull requests that touch the bundle scripts, the chart, the image's Dockerfile or `ui/dashboard/`, and manual): builds a signed core bundle with the Helm chart, the linux/amd64 image and the `make site` docs site from the commit, verifies it with the shipped stdlib verifier on a Python without `cryptography`, refuses an extra member and a wrong key, then installs from the wheelhouse inside `unshare --net` (no route out), runs `nova --version`, one `nova capture` and `nova validate`, renders the bundled chart with `helm template` against a mirror registry, then `docker load`s the bundled image, checks its ID against `bundle-info.json` and runs `nova --version` in it with `--network none`, then serves the bundled docs site inside `unshare --net` (loopback only) and fetches `/docs/`, every site-relative `src`, `srcset` and `href` on it, and its stylesheets' `url()` assets. `ci.yml` `unit`: `tests/packaging_metadata/test_airgap_bundle.py`, `test_airgap_closure.py`, `tests/test_verify_airgap_release.py` | Only the core install (no extras) is exercised offline. The image is single-platform (linux/amd64) and is not pushed to a registry or started as a server. `airgap-bundle.yml` does not run on `main` or on a schedule. No release publishes a bundle |
| **Ansible single-host role** | Opt-in daily `nova backup create` timer (local profile, or `--profile pg`); `deploy/ansible/restore.yml` runs `nova backup verify`, stops the service, runs `nova restore`, migrates both tracks and waits for `/readyz`. Sets stay on the host; no pruning | Set `novafabric_version` and re-run `deploy/ansible/site.yml`: a backup set with the installed release (on by default), stop, pip installs the release, then the MetadataStore track and the registry track migrate (on every run, before any restart), then start and `/readyz`. Rollback: `deploy/ansible/restore.yml` with the pre-upgrade set, then the older version; an older version alone refuses the newer schema | `ansible.yml` (pull requests and pushes on `deploy/ansible/**`): `ansible-playbook --syntax-check` on the three playbooks and `ansible-lint --offline --strict`. `ci.yml` `unit`: `tests/docs/test_ansible_single_host_role.py` (no secret defaults, unit hardening, migration order, every `nova` command resolves against the CLI, no Python plugins in the role) | Only a manual-only job installs the role (twice, in a systemd container: [idempotence check](ansible-idempotence.md), whose script checked Ubuntu 24.04 and Debian 13 on 2026-12-18); nothing runs it on pull requests and there is no Molecule job. The opt-in reverse proxy has not been run against a real nginx. No backup pruning or off-host copy |
| **OpenTofu single-host module** | As the single-host pip server, run on the VM. The data volume is separate from the instance and output by ID; `tofu destroy` is refused while it is protected, and deleting it is a deliberate step ([infrastructure as code](infrastructure-as-code.md#teardown)) | Upgrade and configuration changes are applied on the host (pip and a restart; the systemd unit migrates both schema tracks, MetadataStore then registry, before every start). User-data is ignored after creation, so no input change replaces the instance; a deliberate `-replace` re-attaches the data volume unformatted | `iac-validate.yml` `validate` (pull requests and pushes that touch `deploy/iac/**`): `tofu fmt -check`, `tofu init -backend=false` and `tofu validate` for the module and both examples, plan-only `tofu test` contract tests for the module, and example tests against mock providers (no provider started, no credentials). `ci.yml` `unit`: `tests/docs/test_iac_module_contract.py` (structure and safety rules) | Never applied and never booted on a real VM; the data-volume mount is untested on a real host, and mock providers do not model a provider's own replacement decisions. The AWS example needs a Nitro instance type. No provider lock files are committed. The DSN is written on the host by hand (no secret-store fetch). No object-storage input. A kept disk keeps billing |

## Versions CI pins or tests

Only what a workflow or file on `main` states. "Not pinned" means CI uses
whatever the runner or the action provides on the day.

| Component | Version CI uses | Where it is set | Pinned? |
|---|---|---|---|
| Runner OS | `ubuntu-24.04`, x86_64, for every job | every `.github/workflows/*.yml` | Image label pinned (never `-latest`); patch level is GitHub's |
| Python | 3.12 (the only version in any matrix; patch floats with the runner tool cache) | `python-version: "3.12"` in `ci.yml`, `nightly-scale-gates.yml`, `airgap-bundle.yml`, `publish-pypi.yml` and others | Minor only |
| Python in the image | `python:3.12-slim` | `deploy/docker/Dockerfile` | Tag + digest |
| `uv` | 0.14.0 | every `astral-sh/setup-uv` step; the Dockerfile `uv` stage | Exact |
| Postgres (CI services) | `postgres:16` (16.16 when pinned) in `ci.yml` `integration` and `nightly-scale-gates.yml` `postgres-scale`; `postgres:16-alpine` in `metadata_store_security_gate.yml` | `services:` blocks | Tag + digest |
| Postgres (Kind smoke) | `postgres:16-alpine` | `PG_IMAGE` in `scripts/helm_kind_smoke.sh` | Tag only |
| Postgres (Compose, chart, release bundle) | `postgres:16-alpine` (16.16) | `deploy/docker/docker-compose.yml`, `deploy/docker/release/compose.yaml`, `deploy/helm/novafabric/values.yaml` (`postgres.image`) | Tag + digest of the multi-arch index, equal in all three (`tests/deploy/test_compose_bundle.py`, `tests/deploy/test_chart_db_password.py`). Dependabot (`docker-compose` ecosystem, majors ignored) moves the two Compose files; copy the digest into the chart by hand |
| Kubernetes / Kind | Kind v0.33.0, node image `kindest/node:v1.37.0` (Kubernetes 1.37.0) | `helm-kind.yml` (and the kubeconform schemas in `scripts/chart_schema_check.sh`) | Exact: Kind version, node image by digest; action pinned by SHA |
| Helm | v3.22.1 in every workflow (the Kind smoke also checks its sha256) | `helm-kind.yml`, `release-toolchain.yml`, `publish-chart.yml`, `verify-release.yml`, `airgap-bundle.yml` | Exact; a test keeps every pin equal |
| kubeconform and the Kubernetes API schemas it checks against | kubeconform v0.8.0 (sha256-verified); Kubernetes 1.37.0 schemas from `yannh/kubernetes-json-schema` at a fixed commit | `release-toolchain.yml`, `scripts/chart_schema_check.sh` | Exact |
| Go | 1.27.5 (`go.mod` requires `go 1.27.0`) | `GO_VERSION` in `collector-ci.yml` | Exact |
| OpenTelemetry Collector | `go.opentelemetry.io/collector/otelcol` v0.167.0; OCB `builder` v0.167.0 | `collector/go.mod`, `collector-ci.yml`, `collector/ocb/builder-config.yaml` | Exact (a Go test fails when they drift) |
| Node.js | 22 with `check-latest: true` | `ci.yml` `web` and `browser-gates`, `dashboard.yml`, `airgap-bundle.yml` | Major only, floats on purpose |
| Chromium | The build `@playwright/test` names | `ci.yml` `browser-gates` (`npx playwright install`) | Through `package-lock.json` |
| SLURM, NATS, object storage | Not run against a real service in PR CI. `nightly-scale-gates.yml` `object-store-scale` uses SeaweedFS (`chrislusf/seaweedfs:4.48`, digest-pinned) as the S3-compatible store | `nightly-scale-gates.yml` | Tag + digest (SeaweedFS only) |
| Ansible (lint only) | `ansible-core` 2.22.0, `ansible-lint` 26.11.1, on Python 3.13 from uv | `ANSIBLE_CORE` / `ANSIBLE_LINT` / `UV_PYTHON` in `ansible.yml` | Exact (`uvx --from …==`); their own dependencies are not locked |

How each pin is bumped: [CI workflow matrix, pinned build inputs](../ci.md#pinned-build-inputs-works-today).

## Published artifacts and platforms

Every release workflow first waits for `ci.yml` to be green on the tagged
commit (`require-green-ci.yml`).

| Artifact | Published by | OS / arch | Exercised before publishing |
|---|---|---|---|
| Python wheel and sdist (PyPI) | `publish-pypi.yml` on `v*` tags (`uv build`, `twine check`, SBOM, provenance, install and smoke of the built wheel) | Pure Python (`py3-none-any`); classifier `POSIX :: Linux`, Python 3.12 | Python 3.12 on `ubuntu-24.04` x86_64 (`ci.yml`) |
| Container image (GHCR; Docker Hub only when a token is configured) | `release-image.yml` on `v*` tags (`publish-image.yml` up to v0.109.0); trivy CRITICAL gate per platform before any push, cosign keyless signature, provenance | `linux/amd64`, `linux/arm64` | The same Dockerfile, amd64 only: `release-toolchain.yml` builds it, `helm-kind.yml` builds it from the tree and runs it in Kind. The arm64 image is built at release time but never started in CI: **not verified** |
| Helm chart (GHCR OCI, `oci://ghcr.io/<owner>/charts`) | `publish-chart.yml` on `v*` tags | Architecture-neutral | `helm-kind.yml`, `chart-toolchain`, `helm template` tests |
| GitHub Release notes | `release.yml` on `v*` tags | — | — |
| Compose release bundle (GitHub Release asset, signed `.sigstore.json`) | `verify-release.yml` (daily and manual, from `main`), from v0.110.0 | Architecture-neutral (Compose files that pin images by digest) | `compose-smoke` deploys it once on `ubuntu-24.04` x86_64 before it is attached |
| Not published | Collector binaries and image, air-gap closure bundle | — | Built only in CI or by a maintainer script |

To check what you downloaded, use the [operator playbook](playbook.md) (hashes,
attestations, cosign identity) and the [release manifest](../release-manifest.md).

## Cloud providers

| Provider | In this repository | Maturity |
|---|---|---|
| On-premises or any Linux host | The rows above | As labelled per row |
| AWS | `deploy/iac/examples/aws-ec2`: one EC2 instance and a security group, an OpenTofu wiring of the single-host module. A first slice of #239; validated offline in CI, never applied, not deployed by any workflow | **experimental** |
| Google Cloud | `deploy/iac/examples/gcp-compute`: one Compute Engine VM and firewall rules, an OpenTofu wiring of the single-host module. A first slice of #241; validated offline in CI, never applied, not deployed by any workflow | **experimental** |
| Azure | No example on `main` and none in review. Issue #240 tracks an Azure VM example | **future design** (ROADMAP.md gives no target) |
| Managed Kubernetes (EKS, GKE, AKS) | An optional GKE values overlay for the chart (`deploy/helm/novafabric/values-gke.yaml`), checked by rendering only and never installed on GKE; no EKS or AKS example; the chart is tested only in Kind | GKE overlay **experimental**; EKS and AKS **future design** (epic #228) |

No path above has been deployed to a managed Kubernetes service or a cloud VM
by any workflow in this repository. No workflow creates cloud resources. The
cloud KMS backends for NovaSeal (AWS KMS, Azure Key Vault, GCP KMS) are a
signing feature, not a deployment path; see
[NovaSeal configuration](../novaseal-configuration.md).

## Cost and resource sizing

**Cloud cost is not measured.** This repository publishes no cost figures,
and this page invents none. The resource sizing the repository sets is:

| Source | What it sets |
|---|---|
| [`deploy/helm/novafabric/values.yaml`](../../deploy/helm/novafabric/values.yaml) | `nova` container: requests `cpu: 100m`, `memory: 256Mi`; limit `memory: 1Gi` (no CPU limit). Bundled Postgres: requests `cpu: 100m`, `memory: 256Mi` (no limits). PVCs: data `5Gi`, Postgres `8Gi` |
| [`deploy/helm/novafabric/values-production.yaml`](../../deploy/helm/novafabric/values-production.yaml) | `nova` container: requests `cpu: 250m`, `memory: 512Mi`; limit `memory: 2Gi`. Data PVC `20Gi` |
| [`deploy/helm/janusgraph/values.yaml`](../../deploy/helm/janusgraph/values.yaml) | JanusGraph: requests `cpu: 500m`, `memory: 1Gi`; limits `cpu: 2`, `memory: 4Gi`. Runs as uid/gid 999 (the image's user) with `fsGroup: 999` so a new volume is writable, no privilege escalation, every capability dropped, seccomp `RuntimeDefault`, no Kubernetes API token. Configured the way the image reads it: `JANUS_PROPS_TEMPLATE` (`config.propsTemplate`, default `berkeleyje-lucene`) plus `janusgraph.<key>` / `gremlinserver.port` environment overrides; Gremlin Server settings the chart does not set (timeouts, pools, serializers) are the image's defaults |
| [`deploy/docker/docker-compose.yml`](../../deploy/docker/docker-compose.yml) (header comment) | Default profile: "~512 MB RAM". No `mem_limit` or `deploy.resources` is set on any service |
| [Sizing guide](sizing-guide.md) | Capsule and index storage per 1K / 100K / 1M runs, labelled **estimates** derived from the on-disk formats, not benchmarks. No published memory or CPU benchmark exists for either server process ([§6](sizing-guide.md#6-memory-and-cpu-expectations)) |
| [`deploy/iac/modules/novafabric-single-host`](../../deploy/iac/modules/novafabric-single-host/variables.tf) | `instance_size` tiers `small` 2 vCPU / 4 GiB, `medium` 4 / 16, `large` 8 / 32, and `disk_gib` (default 50). The AWS example maps them to `t3.medium`, `m7i.xlarge`, `m7i.2xlarge`; the GCP example to `e2-medium`, `e2-standard-4`, `e2-standard-8`. Unbenchmarked starting points, no price attached |

The measured figures that exist are latencies and overheads, not costs. Each
holds only under the conditions its source states:

| Figure | Value | Conditions | Source |
|---|---|---|---|
| Fixed cost of one full capture (`python -c pass`), p95 | CI gate: < 2 s | 60 rounds on a shared `ubuntu-24.04` runner, every pull request | `ci.yml` `capture-overhead-gate`; [SLO catalog](../slo.md) |
| Same capture, median | 168.8 ms | One workstation (i7-13700, 24 threads), NovaFabric 0.100.1, 2026-08-05 | [Benchmarks §1](../benchmarks.md#1-capture-overhead) |
| Absolute wall-clock overhead of a full capture, mean | 4.56 s | 30 repetitions per point on one 8-vCPU cloud VM, 2026-08-28; the VM is a benchmark host, not a tested deployment of any path above | [SLO catalog](../slo.md) (`capture.absolute-overhead.mean`) |
| `NovaSeal.seal()` latency, median | CI gate: < 50 ms; 6.86 ms measured | Gate: 100 rounds on a shared runner. Measurement: the workstation above | `ci.yml` `seal-latency-gate`; [Benchmarks §2](../benchmarks.md#2-novaseal-signing-latency) |
| Dashboard API at 100K runs, p95 | Gates of 100–300 ms per endpoint | In-process, SQLite, nightly | `nightly-scale-gates.yml` `dashboard-scale`; [SLO catalog](../slo.md) |

When you estimate cost for your own environment, these are the cost drivers
that the deployment shapes above consume. They are listed without numbers on
purpose:

- **Compute.** One NovaFabric writer process (dashboard or server) and, when
  used, one Postgres instance. Extra uvicorn workers run in the same pod or
  host. Each `prod` profile service adds its own container.
- **Storage.** Capsule bytes grow with every run and dominate the budget
  ([sizing guide §3](sizing-guide.md#3-rough-sizing-table--1k--100k--1m-runs)).
  Persistent volumes, database storage and backup sets come on top.
- **Managed database.** Only when you point `externalDatabase.*` or
  `NOVAFABRIC_POSTGRES_DSN` at a managed Postgres.
- **Network.** Core local mode makes no network calls. The opt-in RFC 3161
  timestamp authority is the one network dependency named in
  [deployment topologies](../architecture/deployment-topologies.md#local-mode-works-today).
  The workload you capture may call model APIs; that traffic is the
  workload's, not NovaFabric's.
- **Logs.** Container stdout and the server's structured logs
  (`--log-format json`), retained by whatever log system you run.

### What each path bills

Prices belong to the provider and change, so this table names resources, not
amounts. The cloud rows are the OpenTofu examples above (both **experimental**),
which no workflow has applied.

| Path | Billed resources it creates | Still billed after teardown | Defaults that set the bill |
|---|---|---|---|
| On-premises / any Linux host (Compose, Ansible, the Helm chart on your cluster) | None of its own: it runs on hosts, storage and backup systems you already operate | What the teardown keeps by default: the Ansible data directory and backups (`deploy/ansible/uninstall.yml`), Compose volumes after `docker compose down`, the chart's PVCs after `helm uninstall` | Storage grows with every capsule ([sizing guide](sizing-guide.md)) |
| AWS (`aws-ec2`) | One EC2 instance with an encrypted gp3 root volume (`os_disk_gib = 20`) and one encrypted gp3 data volume (`disk_gib = 50`). A public IPv4 address only if you ask for one (`associate_public_ip_address = false` by default) | The data volume. With `keep_disk_on_destroy = true`, `tofu destroy` is refused; once you take the volume out of state and destroy the rest, it stays in your account and keeps billing until you delete it ([teardown](../../deploy/iac/examples/aws-ec2/README.md#teardown)) | `region` (required): the region sets the price list. Size tiers map to `t3.medium`, `m7i.xlarge` and `m7i.2xlarge`; `instance_type` overrides them. With no public IP, the first boot needs a route out that you provide and pay for: a NAT gateway, or a mirror in `package_index_url` |
| Google Cloud (`gcp-compute`) | One Compute Engine VM with a `pd-balanced` boot disk (`os_disk_gib = 20`) and one `pd-balanced` data disk (`disk_gib = 50`). An ephemeral external IPv4 address only if you ask for one (`assign_public_ip = false` by default) | The data disk, in the same way (`keep_disk_on_destroy = true`; [teardown](../../deploy/iac/examples/gcp-compute/README.md#teardown)) | `region` (required) and `zone` (required). Size tiers map to `e2-medium`, `e2-standard-4` and `e2-standard-8`; `machine_type` overrides them. With no external IP, the first boot needs a route out that you provide and pay for: Cloud NAT, or a mirror in `package_index_url` |
| Azure | No example exists, so this repository creates nothing to bill. Issue #240 tracks one (**future design**) | — | — |

## Data residency and identity ownership

Every path above is self-hosted, so capsules, registries and backups stay on
storage you provision. NovaFabric does not verify where that storage physically
is. Jurisdiction-aware capsule placement is a separate,
**experimental** feature: see [Data residency](data-residency.md). Identity
stays with you: a local token generated on the host, offline ed25519 tokens
signed by your own key, or your OIDC identity provider (`oidc_issuer_url` in
both cloud examples). NovaFabric runs no identity service of its own, and the
OpenTofu examples (both **experimental**, never applied by any workflow) run
with your cloud credentials, not with any of its own.

| Path | Where the data lives, and who chooses | Encryption the path sets | Cloud identity the host gets | Admin access by default |
|---|---|---|---|---|
| On-premises / any Linux host | The data directory or volumes on storage you provision | None of its own; your storage's encryption applies | None | Whatever you already run |
| AWS (`aws-ec2`) | The data volume in your account, in the region you choose (`region` (required)) and the subnet's availability zone | encrypted gp3 root and data volumes. The example names no `kms_key_id`, so the key is your account's default for EBS encryption ([AWS: EBS encryption](https://docs.aws.amazon.com/ebs/latest/userguide/ebs-encryption.html)) | None: `iam_instance_profile = null` | No SSH key (`key_name = null`) and, in the security group the example creates, no SSH rule until you name `admin_cidrs` (`admin_cidrs = []`). `enable_session_manager = true` creates a role for Session Manager only ([AWS page](aws-ec2.md#identity-and-access)) |
| Google Cloud (`gcp-compute`) | The data disk in your project, in the region and zone you choose (`region` (required), `zone` (required)) | no customer-managed key: the example sets no `disk_encryption_key` | None: `service_account_email = null` | OS Login on and project-wide SSH keys blocked. The example adds no SSH rule until you name `admin_cidrs` (`admin_cidrs = []`), but your network's existing rules still apply: the auto-created `default` network allows SSH from anywhere ([example README](../../deploy/iac/examples/gcp-compute/README.md#what-it-creates)). The example suggests OS Login through IAP |
| Azure | No example exists (#240) | — | — | — |

## Operations checklists

This page does not repeat them. Each checklist carries its own maturity labels.

| Task | Where |
|---|---|
| Fresh install | [Installation](../installation.md) · [Operator playbook §3–4](playbook.md#3-install) · [Server deployment](server-deployment.md) · [Air-gapped install](air-gapped-install.md) |
| Back up and restore | [Backup & restore runbook](backup-restore.md) · [Operator playbook §5–6](playbook.md#5-back-up) |
| Upgrade | [Upgrade guide](upgrade-guide.md) · [Operator playbook §7](playbook.md#7-upgrade) |
| Roll back | [Upgrade guide §7 (downgrades)](upgrade-guide.md#7-downgrades--what-is-and-is-not-supported) · [Operator playbook §8](playbook.md#8-roll-back) |
| Incidents and common failures | [Incident runbook](incident-runbook.md) · [Troubleshooting](troubleshooting.md) |
| Destroy / teardown | Compose release bundle: [bundle README](../../deploy/docker/release/README.md) (`docker compose down` keeps the volumes; never `down -v` unless you mean to delete them). Helm: [chart README, Uninstall](../../deploy/helm/novafabric/README.md#uninstall) (both PVCs are kept by default). OpenTofu: [infrastructure as code, Teardown](infrastructure-as-code.md#teardown) (the data volume is protected by default). Ansible: [role README, Uninstall](../../deploy/ansible/README.md#uninstall) (`deploy/ansible/uninstall.yml` removes the units and the virtualenv; data, backups and the user are kept). Pip: `pip uninstall novafabric` removes the package only, not `NOVAFABRIC_HOME` |

## Evidence snapshot

These are the runs this page was checked against. They show what passed on
those commits, not that every path above works.

| Workflow | Run | Commit | Result |
|---|---|---|---|
| `ci.yml` (all jobs, including `integration`, `golden-capsule` and `web`) | [46921856043](https://github.com/MSKazemi/novafabric/actions/runs/46921856043) | `6e7b579c` (main) | success |
| Browser gates (then a separate workflow, now `ci.yml` `browser-gates`) | [46921855856](https://github.com/MSKazemi/novafabric/actions/runs/46921855856) | `6e7b579c` (main) | success |
| `helm-kind.yml` (nightly) | [46754548860](https://github.com/MSKazemi/novafabric/actions/runs/46754548860) | `563923bf` (main) | success |
| `nightly-scale-gates.yml` | [46733216419](https://github.com/MSKazemi/novafabric/actions/runs/46733216419) | `563923bf` (main) | success |
| `collector-ci.yml` / `release-toolchain.yml` | [46843046439](https://github.com/MSKazemi/novafabric/actions/runs/46843046439) / [46843046532](https://github.com/MSKazemi/novafabric/actions/runs/46843046532) | `a39dc00d` (main) | success |
| `airgap-bundle.yml` (pull-request only) | [46216160099](https://github.com/MSKazemi/novafabric/actions/runs/46216160099) | `8cf54567` (round-5 batch PR) | success |
| `publish-image.yml` / `publish-chart.yml` / `publish-pypi.yml` | [45046197296](https://github.com/MSKazemi/novafabric/actions/runs/45046197296) / [45046197111](https://github.com/MSKazemi/novafabric/actions/runs/45046197111) / [45046196973](https://github.com/MSKazemi/novafabric/actions/runs/45046196973) | tag `v0.109.0` | success |


## Read next

- [Installation options and software stack](../installation.md) — the install guide
- [Operator playbook](playbook.md) — numbered checklists from install to recovery
- [Deployment topologies](../architecture/deployment-topologies.md) — local, server and cluster tiers
- [Server deployment](server-deployment.md) — step-by-step scenarios, including Helm
- [CI workflow matrix](../ci.md) — every workflow's trigger, jobs, timeout and pins
- [Backup & restore runbook](backup-restore.md) · [Upgrade guide](upgrade-guide.md) · [Sizing guide](sizing-guide.md)
- [Air-gapped install](air-gapped-install.md) · [HPC deployment reference](../../deploy/hpc/README.md)
