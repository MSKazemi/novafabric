# Server Deployment Guide

This guide covers seven deployment scenarios. Each scenario
is labelled with its current implementation status per the [docs honesty
rule](../../CONTRIBUTING.md#documentation-status-labels): **works today**, **experimental**, **planned**, or
**future design**.

Choosing between Light, Desktop, Team, Enterprise and Factory? Start with
[Installation options and software stack](../installation.md); this guide covers
server operation, identity, migrations and Kubernetes in more detail.

Sizing the host first? The [capacity planning & sizing guide](sizing-guide.md) covers
storage, memory and CPU from a single laptop to a shared Postgres server.

---

## Scenario 1 — Default local install (SQLite, no server)

**Status: works today** (local toolkit is beta; server and dashboard remain experimental).

The default NovaFabric install requires no server, no database setup, and no
network connectivity. All core commands work out of the box:

```bash
pip install novafabric

nova capture python agent.py
nova validate <run-id>
nova replay <run-id> --mode forensic
nova lineage provenance <run-id>
nova init                      # once: writes the signing key used below
nova export-evidence ~/.novafabric/capsules/01HX.../ \
  --key ~/.novafabric/keys/signing_key.pem --output evidence.zip
```

The local SQLite registry is created automatically at
`$NOVAFABRIC_HOME/registry.db` (by default under `~/.novafabric`) on first use.

> **Changed in v0.99.0.** The default install is 113 MB / 42 packages instead of
> 412 MB / 50 — `duckdb`, `pyarrow`, `python-louvain` and `clickhouse-connect`
> moved to extras (ADR-0222). Every command above is unaffected. Server and
> container deployments are unaffected too: `[server]`/`[serve]` and the shipped
> Dockerfile pull in what they need. If you relied on importing those packages
> after a plain install, use `pip install 'novafabric[all]'`.

### Optional local dashboard

The experimental dashboard is a separate optional extra:

```bash
pip install 'novafabric[serve]'
nova serve --experimental        # opens http://127.0.0.1:4321
```

**Status: experimental.** See [ADR-0027](../decisions.md)
and [`dashboard.md`](../dashboard.md) for limitations.

---

## Scenario 2 — Postgres opt-in

**Status: experimental.**

Operators running a shared team deployment can start the server with the Postgres
backend. SQLite remains the default; Postgres is opt-in.

### What is stored where

**`--backend postgres` does not move the server's data to Postgres today.** The `/v0`
routes read and write the same local files with either backend:

| Data | Where it is, with either backend |
|---|---|
| Capsules | the capsule directory, or the [S3 capsule store](#s3-capsule-store-experimental) |
| Run list (runs cache), assets, evaluation results, lineage | SQLite `registry.db` (`db_path`, `NOVAFABRIC_SERVER_DB_PATH`) |
| API keys, roles, organizations, workspaces, SCIM users, webhooks, usage | the same `registry.db` |
| Run metadata (`runs`, with row-level security) | the MetadataStore that `NOVAFABRIC_METADATA_BACKEND` selects, but an upload adds **no row**: it is written only for a caller with a tenant, and no credential carries one ([Tenancy and isolation](server-admin-guide.md#4-tenancy-and-isolation)) |

**An upload adds no lineage.** `POST /v0/capsules` stores the capsule, its `lineage.jsonl` included,
and writes no lineage rows. `/v0/lineage` answers from the rows in the server's `registry.db`: those
written by a capture that used the same database, or by `nova lineage import`. For a run that was
only uploaded it answers `known: false`, or `known: null` to a caller limited to a workspace. To add
such runs, run `nova lineage import <capsule directory>` on the server host, with
`NOVAFABRIC_DB_PATH` naming the server's database. With the S3 capsule store there is no server
directory to import from: import from your own copy of the capsule.

With `--backend postgres` the server checks the registry schema in Postgres when it starts and
on `/readyz`, reports not ready when Postgres is down, and accepts `--workers` above 1. All
workers then share the one `registry.db`, so they must run on the same host. **Keep and back up
the server's data directory: Postgres does not hold a copy of it.** Use `nova backup create
--profile pg`, or [stop the server before you copy or replace `registry.db`](backup-restore.md#copy-or-replace-the-registry-file). Whether uploads should fill
the metadata tables, and under which tenant, is not decided
([ADR-0271](../decisions.md), proposed).

### Install the server extra

```bash
pip install 'novafabric[server]'
```

### Configure the server

Create `~/.config/novafabric/server.yaml`, or pass `--config <path>` to
`nova server start`. There is no other search path: when neither exists, the
built-in defaults plus the `NOVAFABRIC_SERVER_*` environment overrides apply.

```yaml
# ~/.config/novafabric/server.yaml — host and port are TOP-LEVEL keys.
# (A nested `server:` block is silently ignored.)
backend: postgres
host: "0.0.0.0"
port: 7433
```

Provide the DSN as an environment variable. Secrets are **never** read from the
YAML file — `postgres_dsn`, `offline_key_path`, `scim_token` and `local_token`
are dropped from it on load:

```bash
export NOVAFABRIC_POSTGRES_DSN="postgresql://nova_user:s3cr3t@db.example.com:5432/novafabric"
```

With the `postgres` backend and no DSN, the server does not start: `nova server start`
exits `2`, names `NOVAFABRIC_POSTGRES_DSN` and creates no database.

See [ADR-0029](../decisions.md) for the config design and the
[config file reference](#config-file-reference) below for every key.

### Preflight before you start (experimental)

Run a read-only preflight on the host, as the service user, before the first start and after
any config change:

```bash
nova doctor --check-server --server-config ~/.config/novafabric/server.yaml
```

It reads the same file and environment `nova server start` reads and prints PASS / FAIL /
WARN / SKIP with a one-line fix for: the server extra, the config (parsed and validated by the
server's own loader), the data and capsule directories (exist, writable, not world-writable),
secret-file permissions, the database (the Postgres DSN is reachable and the registry migration
track is at head), the listen port, TLS material and certificate expiry, the local auth token,
the audit log path, and the NovaSeal key when sealing is configured. It exits **1** if any check
FAILs.

It changes nothing: no directory, token or schema stamp is created, no port is bound, no host
name is resolved and no external service is contacted. With the `postgres` backend it opens
at most two short read-only connections to `NOVAFABRIC_POSTGRES_DSN` and never prints the DSN.
Check-by-check detail: [`nova doctor` in the CLI reference](../cli-reference.md#--check-server-server-deployment-preflight-experimental).

### Start the server

```bash
nova server start --backend postgres
# or rely on the config file:
nova server start
```

The startup banner prints the resolved backend and port:

```
Starting NovaFabric server on 0.0.0.0:7433 [backend=postgres, workers=1]
API docs: http://0.0.0.0:7433/docs
Press Ctrl+C to stop.
```

`/docs` is a page without script that links to the OpenAPI document (`/openapi.json`). There is no
interactive API browser: load that document into an OpenAPI client you run.

### Migrate existing SQLite data

To copy the local registry tables into the Postgres backend:

```bash
# Dry run first — see what would be migrated
nova migrate-to-postgres --dry-run

# Full migration
nova migrate-to-postgres \
  --source ~/.novafabric/registry.db \
  --target "$NOVAFABRIC_POSTGRES_DSN" \
  --log migration.jsonl

# Verify the result
nova doctor --check-storage --backend postgres
```

It copies five registry tables (`assets`, `eval_results`, `lineage_nodes`,
`lineage_edges`, `asset_status_history`) and no capsules: capsules stay on the
filesystem. MetadataStore rows (`metadata.db`) need
`nova db migrate-to-postgres`. The `/v0` routes do not read the copied tables
([What is stored where](#what-is-stored-where)): the server keeps using its SQLite
`registry.db`, and what it writes there later is not in the copy.

It is safe to re-run after a partial failure. It inserts with
`ON CONFLICT DO NOTHING`, not an upsert, so a row already in Postgres is never
updated. The SQLite file is never modified or deleted. See
[ADR-0016](../decisions.md) for the migration design.

Exit codes: `0` = success; `1` = a row-count mismatch, or a source table with
rows that this migration does not carry (approvals, label protections and
comments, for example); `2` = a connection or driver error, a missing source
database, or no target DSN.

### Storage health check

```bash
nova doctor --check-storage
nova doctor --check-storage --backend postgres --postgres-dsn "$NOVAFABRIC_POSTGRES_DSN"
```

Output includes backend name, schema version (Alembic), migration status, and
per-table row counts.

---

## Scenario 3 — OIDC setup

**Status: experimental.** The OIDC integration is implemented and tested
against mock OIDC servers. It has not been validated in production against
Keycloak, Auth0, or Okta. The config keys are stable (ADR-0029) but the
behaviour under edge cases (clock skew, key rotation races) may change.

### Config

Add the `oidc` block to your `server.yaml`. OIDC has exactly two keys and is
**on when both are set** — there is no `enabled` flag:

```yaml
backend: postgres
host: "0.0.0.0"
port: 7433
oidc:
  issuer_url: "https://keycloak.example.com/realms/nova"
  audience: "nova-server"
```

- `issuer_url` is the IdP's issuer, written as it appears in the tokens' `iss`
  claim (Auth0's ends in `/`); a configured trailing slash also matches an `iss`
  without one. The server reads the key-set location (`jwks_uri`) from
  `<issuer_url>/.well-known/openid-configuration`, which Keycloak, Okta and
  Auth0 all publish, and falls back to `<issuer_url>/.well-known/jwks.json`
  when there is no discovery document.
- Roles are read from the `nova_roles` claim (falling back to `roles`); the claim
  name is not configurable.
- A token must carry `exp`, `iss`, `aud`, a non-empty string `sub`, and `iat`
  as a number; otherwise it is refused with `401`. An `auth_time` claim is
  optional, but when present it must be a number no later than `iat` (60 s of
  leeway), or the token is refused with `401`. Step-up re-authentication reads
  `auth_time`, else `iat` ([operator guide](../operator-guide.md#step-up-re-authentication)).
- The JWKS is cached for 3600 s; the interval is not configurable. A token whose
  `kid` is not in the cache triggers a re-fetch, but the server fetches at most
  once every 30 s (failed fetches included), so a key the IdP has just rotated
  in is picked up within 30 s; flush the cache (below) to pick it up at once.
- OIDC is configured **in YAML only** — no environment variable configures OIDC sign-in.

### Login from the CLI

**Not usable against a production server today.** `nova login` speaks only to
the server's own *demo* device-grant endpoints (`/v0/auth/device/code`), which
are mounted only when `NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT=1` (off by default).
That demo flow is local-testing scaffolding: the HS256 tokens it mints are
**never accepted** by the real verifier, and it does not contact your IdP.

For a real OIDC deployment, obtain an access token from your identity provider
and pass it as `Authorization: Bearer <token>`; for automation use an API key or
an [offline token](#scenario-4--airgapped--offline-token-mode).

```bash
nova login --server http://nova.example.com:7433   # demo device grant only
```

Against a server without the demo grant, `nova login` exits 1 with that
explanation (not a bare `404`); after a demo login it warns on stderr that the
stored token is not accepted by the server's API.

Credentials are stored in `~/.config/novafabric/credentials.json` at mode `0600`.

### Log out

```bash
nova logout --server http://nova.example.com:7433   # remove one server
nova logout                                           # remove all servers
```

### JWKS cache management

The server caches the OIDC provider's JWKS for 3600 seconds (fixed), and re-fetches it for an
unknown `kid` at most once every 30 seconds, so a random `kid` cannot make the server call the
IdP on every request. To pick up a rotated key immediately, flush the cache without restarting
the server:

```bash
nova server flush-jwks-cache \
  --server http://nova.example.com:7433 \
  --token "$ADMIN_TOKEN"
```

Or use the stored credential (if logged in as admin):

```bash
nova server flush-jwks-cache --server http://nova.example.com:7433
```

---

## Scenario 4 — Airgapped / offline-token mode

**Status: experimental.** Offline tokens require no OIDC provider. Use this
mode for SLURM batch jobs, air-gapped clusters, or any environment where
reaching an external identity provider is not possible. They also work beside
OIDC: with both configured, a token whose `iss` is `nova-offline` (every offline
and service-account token) is verified against the offline key, and every other
token against the IdP.

### How it works

`nova server issue-token` generates an ed25519 keypair on first use when
`--key-path` (default `~/.novafabric/keys/offline-key.pem`) does not exist yet,
writing the private key and a `.pub` public key beside it. The private key signs
JWTs locally; the server verifies them with the public key, without contacting
any external endpoint.

**The server accepts offline tokens only when it is started with
`NOVAFABRIC_OFFLINE_KEY_PATH` pointing at the public key** (environment only —
the YAML key is ignored). Without it, every offline JWT is rejected with 401;
`issue-token` prints this reminder on stderr.

```bash
export NOVAFABRIC_OFFLINE_KEY_PATH=/etc/novafabric/keys/offline-key.pub
nova server start --backend postgres
```

### Generate an offline token

```bash
nova server issue-token \
  --subject slurm-job-launcher@hpc.example.com \
  --roles writer \
  --expires-in 90d \
  --key-path /etc/novafabric/keys/offline-key.pem
```

The command prints the raw JWT — and nothing else — on stdout; every status
line (including the keypair-generation messages on the very first call) goes to
stderr, so `$(…)` captures only the token. Store it securely:

```bash
TOKEN=$(nova server issue-token --subject ci-runner --roles writer --expires-in 30d)
```

For SLURM jobs, pass the token via a job environment variable. `sbatch` copies its own
environment into the job by default (`--export=ALL`), so submit from a minimal environment
that carries the token and nothing else from your shell:

```bash
env -i PATH="$PATH" HOME="$HOME" NOVA_TOKEN="$TOKEN" sbatch job.sh
```

`NOVA_TOKEN` is only a name for your job script: NovaFabric does not read it. The
script must send it itself, for example as `Authorization: Bearer $NOVA_TOKEN`.

`issue-token` also reads its key path from `NOVAFABRIC_OFFLINE_KEY_PATH` when
`--key-path` is not given. The variable names **one keypair by either of its
files**: given `offline-key.pub`, `issue-token` signs with the private key next to
it (`offline-key.pem`, else `offline-key.key`, else `offline-key`), so the same
export works for the server and for issuing (works today):

```bash
NOVAFABRIC_OFFLINE_KEY_PATH=/etc/novafabric/keys/offline-key.pub \
  nova server issue-token --subject user@example.com --roles reader
```

On a verify-only host that holds just the `.pub`, `issue-token` refuses with
exit 2 and names the missing private key; it never generates a new keypair over
a public key the server trusts. (Before 2026-10-23 it read the `.pub` as a private
key and failed, or — when the `.pub` did not exist yet — wrote the public key over
the private one.) Service-account creation on the server follows the same rule:
it needs the private key and answers 400 when the server was given only the `.pub`.

### Revoke a token

Each issued token has a `jti` (token ID) claim. Revoke it by ID on each server
that accepts it (experimental; needs an admin bearer token):

```bash
nova server revoke-token <token-id> --server https://nova.example.com --token "$ADMIN_TOKEN"
```

This records the revocation in that server's registry
(`POST /v0/admin/offline-tokens/{jti}/revoke`), which the server checks on every
offline-token request, so the token returns HTTP 401 on the next call even when
the server holds only the `.pub`.

Without `--server`, the revocation is recorded only in a SQLite file next to the
key, `<key-dir>/offline-key-tokens.db`, whatever the server backend. A server
sees that revocation only if it reads that same file, so it works only on the
host whose key directory the server uses.

### Config for offline mode

There is no YAML for the offline key: `offline_key_path` in the config file is
ignored. Set `NOVAFABRIC_OFFLINE_KEY_PATH` in the server's environment (above).
Keep the private key owned by the issuing user at mode `0600` (it is generated
that way); the server does not check the key file's permissions itself.

### Native listener TLS (ADR-0241, experimental)

Both `nova server start` and `nova serve` can terminate TLS themselves — for
deployments with no reverse proxy in front (HPC login/compute nodes, plain
VMs):

```yaml
# server.yaml
tls:
  enabled: true
  cert_path: /etc/novafabric/tls/server.crt
  key_path: /etc/novafabric/tls/server.key   # must be chmod 600
```

or `NOVA_TLS_ENABLED=1` + `NOVA_TLS_CERT_PATH` + `NOVA_TLS_KEY_PATH`
(`nova serve` takes `--tls-cert` / `--tls-key`). Works with `--workers N`.
Validation is fail-closed at launch: a missing file or a group/world-readable
key refuses to start rather than silently serving plaintext. Certificate
issuance and rotation stay with your PKI (rotation = replace files, restart);
NovaFabric never operates a CA. The reverse-proxy posture remains fully
supported — pick one termination point, not both.

CI starts `nova server start` with these variables and a certificate from a
throwaway CA (`tests/server/test_tls.py`, `ci.yml` `unit`). A client that
trusts that CA gets an answer; a client that trusts another CA and a plain
HTTP client do not. It runs on loopback with one worker. Certificate rotation,
`--workers N` over TLS and a reverse proxy are not covered by that test.

For `nova serve` behind a proxy: if the proxy runs on the same host, does not add a forwarding header and no host is listed, set the [diff caps](../api-reference.md#long-runs-paging-and-the-comparison-limits) explicitly (`--max-diff-calls` / `--max-diff-bytes`, or `NOVA_SERVE_MAX_DIFF_CALLS` / `NOVA_SERVE_MAX_DIFF_BYTES`), because the server then treats requests as local.
(`nova server` has no diff route.)

---

## Scenario 5 — Kubernetes (Helm)

**Status: experimental.** Deploys `nova server start` (the multi-user REST API, with
OIDC/RBAC) by default since v0.102.0, backed by Postgres.

⚠ **The default changed in v0.102.0 (ADR-0230), and an upgrade will refuse until you say
which side you want.** The chart previously shipped `mode: dashboard` with
`serve.insecure: true` — the `nova serve` dashboard bound beyond loopback over plain HTTP,
behind a single shared token that carries full, irreversible power over signed evidence. That
pair matched **none** of [ADR-0042](../decisions.md)'s four named, tested and supported
deployment tiers.

| Values | Effect |
|---|---|
| *(stock)* | `nova server start`, no `--insecure`. Terminate TLS at the ingress. |
| `mode: dashboard` | `nova serve`. A pod must bind `0.0.0.0` for its Service and probes, and `nova serve` refuses a non-loopback bind without `--insecure` (exit 2), so **`helm template` refuses to render** `mode: dashboard` unless `serve.insecure: true` and the acknowledgement below are also set — rather than rendering a pod that crash-loops. Terminate TLS at the ingress in front of it. |
| `serve.insecure: true` | **`helm template` fails** unless `serve.acknowledgeInsecureExposure` is set to `i-accept-serving-evidence-over-plain-http`. |
| upgrading from < v0.102.0 | **fails** until `upgradeAcknowledged: true`; the message carries the exact values that restore the old behaviour. Charts up to 0.129.0 fail on every upgrade without it, and so does a render that cannot read the running Deployment (`helm template --is-upgrade`, `helm upgrade --dry-run=client`). |

The dashboard is **not** read-only and has not been since v0.8 — it exposes
`DELETE /api/runs/{id}`, `POST /api/compliance/pii/erase`, `POST /api/seal/{id}/bypass` and
`POST /api/admin/roles`. Since [ADR-0228](../decisions.md) every route carries a scope, so a
narrower credential can be minted, but the shared token still holds `admin`. Harden the access
model (TLS, auth) before exposing publicly.

### Install distribution channels

NovaFabric ships to three channels from the public repository, each on a `v*` tag:

| Channel | Location | Pull |
|---|---|---|
| **PyPI** | `pypi.org/project/novafabric` | `pip install novafabric` |
| **Container image (GHCR)** | `ghcr.io/mskazemi/novafabric` | `docker pull ghcr.io/mskazemi/novafabric:<X.Y.Z>` |
| **Helm chart (GHCR OCI)** | `oci://ghcr.io/mskazemi/charts/novafabric` | `helm install … oci://ghcr.io/mskazemi/charts/novafabric` |
| **Container image (Docker Hub mirror)** | `docker.io/kazemi/novafabric` | `docker pull kazemi/novafabric:<X.Y.Z>` |

Images are multi-arch (`linux/amd64`, `linux/arm64`). GHCR is the canonical
registry: prefer it, since Docker Hub limits how often one address may pull
without signing in. Docker Hub is an optional mirror that receives the same
digest after the same scan; it is populated only when a `DOCKERHUB_TOKEN` secret is configured in the
repository's `release` environment (an environment secret, readable only by the
release jobs; see the [release process](../release-process.md), "Maintainer settings").

### Verifying release artifacts (supply chain)

Published images and wheels are signed and carry an SBOM + SLSA build
provenance — the provenance platform attesting its own supply chain.

```bash
# Image: keyless cosign signature (Sigstore/Fulcio + Rekor transparency log).
# The exact identity is the release workflow on the release tag. Releases after
# v0.109.0 are signed by release-image.yml (only a v* tag run signs; a run on any
# other ref is scan-only):
cosign verify ghcr.io/mskazemi/novafabric:<X.Y.Z> \
  --certificate-identity 'https://github.com/MSKazemi/novafabric/.github/workflows/release-image.yml@refs/tags/v<X.Y.Z>' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
# Releases up to and including v0.109.0 were signed by publish-image.yml:
cosign verify ghcr.io/mskazemi/novafabric:<X.Y.Z> \
  --certificate-identity 'https://github.com/MSKazemi/novafabric/.github/workflows/publish-image.yml@refs/tags/v<X.Y.Z>' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com

# Image: SLSA build provenance + SBOM (attached as OCI referrers)
gh attestation verify oci://ghcr.io/mskazemi/novafabric:<X.Y.Z> \
  --repo MSKazemi/novafabric
cosign download sbom ghcr.io/mskazemi/novafabric:<X.Y.Z>

# Wheel: SLSA provenance for the PyPI distribution
gh attestation verify novafabric-<X.Y.Z>-py3-none-any.whl --repo MSKazemi/novafabric
```

### Quick start (bundled Postgres, evaluation only)

The bundled Postgres has no default password from chart v0.110.0 on (the chart refuses to render without
one; charts up to v0.109.0 defaulted to `nova`). Generate one and keep it: every later
`helm upgrade` must pass the same value. Details, including upgrading an install that used the
old default:
[chart README, Database password](../../deploy/helm/novafabric/README.md#database-password).

```bash
helm install nova oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> \
  --set postgres.auth.password=$(openssl rand -hex 32)
kubectl rollout status deploy/nova-novafabric
kubectl port-forward svc/nova-novafabric 4321:4321
# The default mode is `server` (REST API, no /dashboard). The local bearer token
# is NOT printed to the logs in a container (only a fingerprint); read it from
# $NOVAFABRIC_HOME/.server-token inside the pod:
TOKEN=$(kubectl exec svc/nova-novafabric -- sh -c 'cat "$NOVAFABRIC_HOME/.server-token"')
curl -H "Authorization: Bearer $TOKEN" http://localhost:4321/v0/version
```

### Production (external managed Postgres)

The chart ships a layered production values file,
[`values-production.yaml`](../../deploy/helm/novafabric/values-production.yaml): no bundled
Postgres, the database password only from a Secret you create (`helm template` refuses
anything else), a read-only root filesystem with an `emptyDir` at `/tmp`, seccomp
`RuntimeDefault`, no Kubernetes API token in the pod, an ingress-only NetworkPolicy (HTTP port
only; checked by rendering, its enforcement is not tested in a live cluster), and explicit requests and a memory limit. It is rendered with real Helm in CI;
installing it into a live cluster is not exercised by this repository's CI. Pin the image by
content with `--set image.digest=sha256:<digest of the release>`; the chart's
`values.schema.json` rejects a malformed digest or a wrongly typed value before rendering.

```bash
kubectl create secret generic nova-db --from-literal=password='<db password>'
helm pull oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> --untar
helm install nova ./novafabric \
  -f ./novafabric/values-production.yaml \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.existingSecret=nova-db
```

It leaves ingress/TLS, OIDC (`server.yaml`), narrowing the NetworkPolicy to your ingress
controller (`networkPolicy.ingressFrom`), egress policy and Postgres operations to you;
the chart README's [Production values](../../deploy/helm/novafabric/README.md#production-values)
section lists exactly what it sets and what it does not. Without the file, the equivalent
database settings are:

```bash
helm install nova oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> \
  --set postgres.enabled=false \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.existingSecret=nova-db \
  --set ingress.enabled=true \
  --set ingress.hosts[0].host=novafabric.example.com
```

The chart runs non-root by default (uid/gid/fsGroup 1000, all capabilities
dropped) and applies schema migrations via an init container. See
[`deploy/helm/novafabric/README.md`](../../deploy/helm/novafabric/README.md) for
the full values reference.

**Tested in CI (experimental).** The `helm-kind.yml` workflow installs the chart into a
throwaway Kind cluster on pull requests that touch the chart, the server code, the migrations,
the MetadataStore code, the dependency lock or the Dockerfile, and nightly. It uses the image
built from the same tree, an external-Postgres layout whose password comes from
`externalDatabase.existingSecret`, and a random API token. It checks `/livez`, `/readyz`, an
authenticated `GET /v0/version` (and that the same call is refused without the token) and
`GET /metrics`, after which it checks that the server bootstrapped the MetadataStore tables in
the same database. It repeats these checks after a `helm upgrade` and a `helm rollback`, and
checks that the data volume survives both. It then runs `helm uninstall`, checks the data volume
is kept, and installs the same release again onto it, with the same checks. A second run installs the newest published chart
with its published image, upgrades it to the tree's chart and image, and rolls back, with the same
checks after each step. The rollback is skipped, with a warning, when the tree has added a
database migration since that release. Steps and local usage: the chart README's
[CI section](../../deploy/helm/novafabric/README.md#ci-kind-install-upgrade-rollback-and-reinstall).

> **Dashboard vs. server mode.** The **chart** defaults to server mode
> (`mode: server`, since v0.102.0). The **container image** on its own still
> defaults to `nova serve` (`NOVA_MODE=dashboard`) — the experimental dashboard.
> **It is not read-only:** it exposes irreversible operations including run
> deletion, PII erasure, and seal bypass, all behind a single token. For the
> multi-user REST API with OIDC/RBAC over Postgres, use **server mode** (Scenario 6).

---

## Scenario 6 — Hardened server mode (container / Helm)

Runs the multi-user REST API (`nova server start`, OIDC/RBAC over Postgres)
instead of the dashboard. Auth is **on** by default: configure OIDC through the
`oidc:` block of a mounted `server.yaml` (no environment variable configures
OIDC sign-in), or the server generates a local bearer token
(`--insecure-no-auth` is never used). Migrations always upgrade to the packaged
schema **head** — the server refuses to start when stamped behind head, so a
pinned-below revision breaks the deploy.

### Container (Docker / Compose)

Set `NOVA_MODE=server` on the image. It listens on `NOVA_PORT` (default `7433`)
and, with `NOVA_WORKERS>1`, runs that many uvicorn workers (requires Postgres).
With the bundled `docker-compose.yml`, put `NOVA_MODE=server` in `deploy/docker/.env` and run
`make dev-up`: the server answers on `127.0.0.1:4321`
([variables](../operator-guide.md#76-deployment-mode-dashboard-or-server-nova_mode)). With
`docker run`:

The entrypoint waits for Postgres with `pg_isready` against `PGHOST` (default
`postgres`) / `PGPORT` / `PGUSER`, then, in server mode, runs
`nova db upgrade --backend postgres` (the MetadataStore track, which reads
`NOVAFABRIC_METADATA_DSN`) and then
`nova db upgrade --track registry --backend postgres` (the registry track, which
reads `NOVAFABRIC_POSTGRES_DSN` and is what the server's schema-skew guard
checks). Each track keeps its own version table, so both DSNs can name the same
database. Set all of them:

```bash
docker run -e NOVA_MODE=server \
  -e PGHOST=my-pg -e PGUSER=nova \
  -e NOVAFABRIC_POSTGRES_DSN=postgresql://nova:***@my-pg:5432/nova \
  -e NOVAFABRIC_METADATA_DSN=postgresql://nova:***@my-pg:5432/nova \
  -e NOVA_WORKERS=4 \
  -v nova-data:/data/nova \
  -p 127.0.0.1:7433:7433 ghcr.io/mskazemi/novafabric:<X.Y.Z>
```

This publishes the server on this machine only. Before you publish it on another address, put TLS in
front of it or turn it on in the server: the token travels in every request.

For OIDC, mount a `server.yaml` with an `oidc:` block at
`/home/nova/.config/novafabric/server.yaml`, the container user's
`~/.config/novafabric/server.yaml` (see Scenario 3). The file must be readable by uid 1000:
add `-v "$PWD/server.yaml:/home/nova/.config/novafabric/server.yaml:ro"`.

Everything the server keeps is under `/data/nova`, a volume. Name it, as above, to reuse it
in a new container; without a name each new container starts with an empty one. The image
sets:

| Variable | Value in the image | Holds |
|---|---|---|
| `NOVAFABRIC_HOME` | `/data/nova` | Server token, keys, server-mode capsules |
| `NOVAFABRIC_AUDIT_LOG_PATH` | `/data/nova/audit/audit.jsonl` | The hash-chained audit log |
| `NOVAFABRIC_KEYRING_DIR` | `/data/nova/keyring` | The trust keyring |
| `NOVAFABRIC_VIEWS_DIR` | `/data/nova/views` | Saved views |

`-e`, the Compose files and the Helm chart override them. `/home/nova` is writable but is
not a volume: what is written there goes with the container. Images up to v0.122.0 set none
of them and used `/home/nova`: if you mounted it, read
[the upgrade note](upgrade-guide.md#54-a-container-started-with-docker-run-home-audit-log-and-keyring)
before you replace the container.

A platform that assigns the user id (for example `--user 12345:0`) works with a new named
volume, which group 0 can write. Keep the same user id for that volume: the files are
private to the user that made them. A host directory keeps its own owner and mode.

**With the bundled Compose file** (`deploy/docker/docker-compose.yml`), the
DSNs are assembled from `NOVA_POSTGRES_PASSWORD`, which has no default: Compose
refuses to start until it is set. Generate it (and the stack's other secrets)
once with `python3 scripts/compose_bootstrap.py`, which writes them into the
git-ignored `deploy/docker/.env` with mode `0600` and never prints them, then
start the stack. An existing stack's Postgres volume keeps the password it was
initialised with; follow
[Upgrading a stack created before this change](../installation.md#upgrading-a-stack-created-before-this-change)
rather than generating a new one over it.

Before the first `docker compose up` (and after changing `.env` or the host), run
the read-only Compose preflight (**experimental**):

```bash
python3 scripts/compose_preflight.py                 # add --profile prod for the full stack
```

It is the Compose counterpart of `nova doctor --check-server` above and needs no
NovaFabric install: Docker Engine and the Compose v2 plugin, host architecture,
the `.env` file's permissions, every required secret (set, not a placeholder or a
demonstration value; never printed), the published ports (free, bound to
`127.0.0.1`), the data directories (present, writable by the container's uid
1000), free disk, whether each image is pinned by digest, and the NovaFabric
service's authentication and TLS settings against where its ports are published
(`auth-tls:<service>`). With
`--backup-dir <dir>` it also checks that the directory backups are written to
exists, and that its newest backup is at most a week old (`--max-backup-age-days`).
It exits **1** only
on a FAIL, writes nothing, runs only `docker info` and `docker compose version`,
and contacts no registry. Check-by-check detail:
[Preflight before `docker compose up`](../installation.md#preflight-before-docker-compose-up-experimental).

### Helm

```bash
helm install nova oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> \
  --set mode=server \
  --set server.port=7433 \
  --set server.workers=4 \
  --set postgres.enabled=false \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.existingSecret=nova-db
```

In server mode the chart's migration init container runs both Alembic tracks
against the one database: first `nova db upgrade --backend postgres --revision head`
(the MetadataStore track), then `nova db upgrade --track registry --backend postgres`
(the registry track, which the server's schema-skew guard checks; `dbRevision` pins
this one, a registry-track revision such as `p0001`). Each track keeps its own
version table, `alembic_version_metadata` and `alembic_version`, so neither
overwrites the other's stamp (works today, new in v0.110.0). Earlier charts shared one
`alembic_version` table: running the MetadataStore track stamped it `v005` and
`nova server start` refused with `SchemaSkewError`, so a later chart ran only the
registry track. A database stamped `v005` that way is repaired on upgrade: the
MetadataStore step moves the stamp to its own table, then the registry step creates
the registry tables
([upgrade guide §4b](upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move),
which also lists the states it refuses and the reverse move for a rollback).

The `resources` value applies to the `migrate` init container as well as the app
container, so a namespace ResourceQuota that requires limits admits the pod, and a
large migration is bounded by the same memory limit. Init containers run first, so
this does not add to the pod's request.

Because the init container now migrates the MetadataStore track, its tables exist
before the server starts. A missing `CREATE ROLE … BYPASSRLS` privilege fails the
init container instead of the first MetadataStore call. Upgrading a database the
server bootstrapped itself rebuilds `runs` as a partitioned table, which needs a
superuser or `BYPASSRLS` role once
([upgrade guide §4c](upgrade-guide.md#4c-metadatastore-tables-in-server-mode)).

In server mode the chart's readiness/liveness probes hit `/readyz` and `/livez`
(both modes expose them); `/readyz` gates traffic on database reachability and
schema-skew. The bundled evaluation Postgres reports ready only once it accepts TCP
connections (`pg_isready -h 127.0.0.1`), not while its first-start init server is
listening on the Unix socket alone. Provide OIDC config as a mounted `server.yaml` (the `oidc:` block) —
`extraEnv` cannot enable OIDC, because no environment variable configures OIDC sign-in.

---

## Scenario 7 — Single host under systemd (Ansible role)

**Status: experimental.** CI lints the role and syntax-checks its playbooks. A manual
job installs it twice in a systemd container and checks that the re-run changes nothing
(see [the idempotence check](ansible-idempotence.md)); no job runs on pull requests yet.

For a VM or on-premises server without Kubernetes,
[`deploy/ansible/`](../../deploy/ansible/README.md) installs `nova server start` with
an Ansible role:

- a `novafabric` system user, and `novafabric[server]==<version>` in a virtualenv at
  `/opt/novafabric/venv`; the version has no default, you pin it;
- `/etc/novafabric/server.yaml` without secrets, and the DSN and tokens in a
  `secrets.env` (mode 0600, root) filled from your ansible-vault. Only systemd reads
  it: the service, and every `nova` command that needs a secret, which the role runs as
  a transient unit (`systemd-run`). No secret is in an Ansible task's arguments or
  environment;
- a systemd unit with `NoNewPrivileges`, `ProtectSystem=strict` and
  `ReadWritePaths=/var/lib/novafabric` (the data directory) as the only writable path;
- on an upgrade (a different `novafabric_version`), a backup set with the installed
  release first (on by default), then the service is stopped before pip replaces it. With no installed
  release but data another one migrated (after `uninstall.yml`), the set is taken with
  the new release, before the migrations;
- both migration tracks on every run, before any restart: `nova db upgrade --backend
  <backend>` (MetadataStore) first, then `nova db upgrade --track registry --backend
  <backend>`, the same order as the Docker image and the Helm chart. A failed migration
  is retried on the next run, so the new release never starts on the old schema; then a
  wait for `/readyz`;
- an opt-in daily `nova backup create` timer, a `restore.yml` that runs
  `nova backup verify` and `nova restore`, and an `uninstall.yml` that keeps data and
  backups.

```bash
cd deploy/ansible
cp inventory.example.yml inventory.yml     # host + novafabric_version
ansible-playbook -i inventory.yml site.yml --ask-vault-pass
```

Postgres stays yours: the role installs none and takes `novafabric_postgres_dsn` from
your vault, with no default. The registry and the MetadataStore share that database, as
in the chart. On a database an earlier chart or image migrated, the first MetadataStore
run moves its stamp to `alembic_version_metadata` once
([upgrade guide §4b](upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move)).
Ansible itself runs on your controller; it is not a NovaFabric dependency. TLS
certificates, firewalling and where backup sets are kept are also yours. The role can put
nginx in front of the loopback server with your certificate (opt-in, experimental:
[TLS reverse proxy](../../deploy/ansible/README.md#tls-reverse-proxy-opt-in)). The README
lists every variable, the recovery steps and the rollback (install the older release, then
restore the pre-upgrade set with it; an older release alone refuses the newer schema).

---

## How the server authenticates a request

Every API request carries one bearer credential. The server tries the credential
types in this order and stops at the first that applies; a credential that applies
but fails verification is rejected with 401 rather than passed on:

```mermaid
flowchart TD
    R["Request with<br/>Authorization: Bearer …"] --> K{"API key<br/>(nvfk_…)?"}
    K -- valid --> OK["authenticated"]
    K -- "not an API key" --> O{"OIDC configured?<br/>oidc.issuer_url + audience"}
    O -- yes --> N{"offline key set and<br/>iss = nova-offline?"}
    N -- yes --> T
    N -- no --> J["verify JWT against<br/>the IdP's JWKS"]
    J --> OK
    O -- no --> F{"JWT-shaped and server started with<br/>NOVAFABRIC_OFFLINE_KEY_PATH?"}
    F -- yes --> T["verify offline ed25519 token<br/>+ revocation record"]
    T --> OK
    F -- no --> L["compare with the local token<br/>$NOVAFABRIC_HOME/.server-token"]
    L --> OK
```

`insecure_no_auth: true` (never in production) replaces the last step with anonymous
admin access. Roles then come from the credential, as described below.

**Response headers** *(experimental, v0.124.0)*. Every response carries
`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`
and a `Content-Security-Policy` that loads and runs nothing. An answer to a request with an
`Authorization` header that names no cache policy of its own is sent with
`Cache-Control: private, no-store`. Over TLS (on the server or at a trusted proxy) a
non-loopback host name also gets `Strict-Transport-Security: max-age=31536000`, so do not
reuse that name for plain HTTP. An unhandled server error (500)
carries the same headers, and its body is only `Internal Server Error`.

---

## Role assignment

**Status: experimental.** Roles are enforced on all server API endpoints per
[ADR-0018](../decisions.md).

The four built-in roles are:

| Role | Permissions |
|---|---|
| `reader` | Read capsules, assets, lineage, replays |
| `writer` | Reader + create/upload capsules and assets, export evidence bundles (written only inside the server's evidence directory). It cannot read a bundle back: `GET /v0/evidence/{bundle_id}` and `/download` need `auditor` or `admin` |
| `admin` | Writer + manage roles, tokens, server config |
| `auditor` | Read audit logs and evidence bundles; cannot read raw capsule content |

### Export a bundle and download it

The simplest credential that can upload, export and download without being `admin` is an API key
with two roles (experimental):

```bash
nova server api-key create --owner ci-bot --roles writer,auditor   # prints the key once
curl -H "Authorization: Bearer $NOVA_API_KEY" -H 'Content-Type: application/json' \
  -d '{"run_id": "<run-id>"}' http://127.0.0.1:7433/v0/evidence       # answers bundle_id
curl -H "Authorization: Bearer $NOVA_API_KEY" -o bundle.zip \
  http://127.0.0.1:7433/v0/evidence/<bundle-id>/download
nova verify bundle.zip
```

Upload a capsule first with `POST /v0/capsules`: a multipart form whose `capsule` field is a ZIP of
the capsule directory. A `bundle_id` lives in the memory of the server process that built it. It is
`404` after a restart, on another `--workers` process, and once the same run is exported again;
export again to get a new one.

### Assign a role

```bash
nova server assign-role user@example.com writer
nova server assign-role ci-runner@cluster admin --assigned-by ops-team
```

Roles are stored in the `role_assignments` table. When using OIDC, roles can
also be carried in the `nova_roles` (or `roles`) JWT claim. **The token's own
roles are checked first;** `role_assignments` rows are only a fallback — never for
an API key or an offline token issued with `--roles`, whose roles are their whole
grant — and that fallback is consulted only once the workspace/org model is in use (at least one
scoped membership or service account exists, ADR-0178). ⚠ In a stock deployment
that has neither, a recorded row has **no effect** on OIDC or offline-token
principals. `assign-role` still writes the row (the last-admin guard counts it,
and it takes effect the moment the workspace/org model is in use), but it then
prints `Role '<role>' recorded for '<subject>'` and a `warning: this assignment is
not in force` on stderr instead of claiming success. `GET /v0/admin/roles`
reports the same thing per row as `effective_now`. To grant a role in a stock
deployment today, carry it in the token: the OIDC `nova_roles`/`roles` claim, or
`nova server issue-token --roles …`. `promoter` and `approver` also exist for
separation-of-duties and SCIM group mapping (`nova server scim-map-group`).

---

## SCIM provisioning (experimental)

**Status: experimental** (ADR-0139: discovery, Users and Groups). Lets an
enterprise IdP (Okta, Entra ID, OneLogin, Keycloak) push the user lifecycle —
create, deactivate, delete — into the server over standard SCIM 2.0
(RFC 7643/7644). Server-mode only; local mode is structurally unaffected.

### Enable it

SCIM is doubly opt-in and **disabled by default**. Both of these must be set
before the `/scim/v2/*` endpoints exist (otherwise they return plain 404):

```yaml
# server config (ADR-0029)
scim:
  enabled: true
```

```bash
# The dedicated provisioning bearer token — env var only, never YAML.
export NOVAFABRIC_SCIM_TOKEN="<long random secret>"
# (flag can also be set via env: NOVAFABRIC_SERVER_SCIM_ENABLED=true)
```

The IdP authenticates with `Authorization: Bearer $NOVAFABRIC_SCIM_TOKEN`.
This token is provisioning-scoped: it is not a JWT and grants **no** access
to the `/v0/` API, capsules, assets, lineage, or evidence.

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/scim/v2/Users` | Provision a user (409 `uniqueness` on duplicate `userName`). Here and in a `PATCH`, the letter case of attribute names does not count (`Active`); one given in two spellings is a 400, and so is a create without `active` but with an unknown key that ends in it (`isActive`). The full name `urn:ietf:params:scim:schemas:core:2.0:User:active` is the same attribute; an object below that schema name that holds one of them, or such an unknown key, is a 400. |
| `GET` | `/scim/v2/Users/{id}` | Read one user. |
| `GET` | `/scim/v2/Users?filter=…` | List; `eq` filter on `userName`/`externalId`/`active`; `startIndex`/`count` paging, at most 200 per page. |
| `PATCH` | `/scim/v2/Users/{id}` | Partial update — `active: false` **de-provisions** (Okta and Entra ID PATCH dialects accepted). |
| `PUT` | `/scim/v2/Users/{id}` | Full-replace update (**experimental**), as an Okta custom app sends every change, and OneLogin [according to its developer guide](https://developers.onelogin.com/docs/scim/implement-scim-api): `active: false` **de-provisions** as in a `PATCH`. Without `active` the user stays active or inactive; without `externalId`, `displayName` or `emails` that value is cleared. Names of attributes are read as in a create. The `userName` cannot change: another one is a 400 (letter case does not count), so the updates of a user who was renamed at the IdP are refused, but with `active: false` the user is de-provisioned and keeps the stored name. |
| `DELETE` | `/scim/v2/Users/{id}` | Hard delete (discouraged; prefer deactivate — it preserves the trail). Leaves a tombstone that keeps the `userName` blocked. |
| `POST` | `/scim/v2/Groups` | Provision a group (group→role mapping applied via `nova server scim-map-group`). A group has at most 100,000 members: a create or change over that is a 413. |
| `GET` | `/scim/v2/Groups/{id}` | Read one group. |
| `GET` | `/scim/v2/Groups?filter=…` | List; `eq` filter on `displayName`/`externalId`; paged like Users. |
| `PATCH` | `/scim/v2/Groups/{id}` | Membership change: `add` or `remove` with path `members` and the members in `value` (the Entra ID form), or `remove` with path `members[value eq "<id>"]`. `remove` with path `members` and no `value` empties the group. A `value` of `null`, a member entry without a `value`, an `add` without a `value`, or a `remove` with an unknown key in place of `value` (`Value`) is a 400, and `replace` is refused: use `PUT`. |
| `PUT` | `/scim/v2/Groups/{id}` | Full-replace update: without `members` it empties the group. Here and in a create, the letter case of `members`, `displayName`, `externalId` and `schemas` does not count (`Members`); one given in two spellings is a 400, and so is a body without `members` but with an unknown key that ends in it (`groupMembers`). The full name `urn:ietf:params:scim:schemas:core:2.0:Group:members` is the same attribute; an object below that schema name that holds one of them, or such an unknown key, is a 400. |
| `DELETE` | `/scim/v2/Groups/{id}` | Delete a group. |
| `GET` | `/scim/v2/ServiceProviderConfig`, `/ResourceTypes`, `/Schemas` | SCIM capability discovery. |

Responses use `application/scim+json` and the RFC 7644 error envelope, not
the NovaFabric `/v0/` error model.

Okta renames a group, or sends all its members, with a `replace` in a group `PATCH`. That is
refused with a `400`.

### What a name may hold (experimental)

- A new name of a SCIM user or group, an organization or a workspace, a new workspace membership
  `principal`, role `subject` or API key `owner` is refused when it is longer than 1,024
  characters (256 on the `/v0` routes), shows nothing (empty, only
  spaces, joiners or blank-looking characters), is `.` or `..`, or holds a control character (`NUL`, a tab and a
  line break are ones), a line or paragraph separator (U+2028, U+2029), a space other than the ASCII
  one (a no-break or an ideographic space, for example), a bidirectional control (U+202A–U+202E,
  U+2066–U+2069), a zero-width space (U+200B), a byte order mark (U+FEFF) or another character that
  is not seen, such as a soft hyphen, a word joiner or a tag character. SCIM answers `400`
  (`invalidValue`), `/v0` routes and `POST /api/admin/roles` answer `422`. The zero-width joiners
  U+200C and U+200D and the direction marks are accepted where the text around them needs them:
  Persian, Arabic, several Indic scripts and emoji sequences are spelled with them. Names that look
  alike in other ways are not told apart. The check is on HTTP requests: `nova server assign-role`
  and `nova server api-key create` do not make it.
- A role `subject`, an API key `owner` and a membership `principal` are stored as they were sent:
  spaces at the start or end are neither trimmed nor refused, so `"bob "` is another name than
  `bob`. The `displayName` of a SCIM user is not checked at all: no role, token or key is found by it.
- A new `userName` that starts or ends with a space is a `400` too. It is refused, not trimmed: the
  `userName` is compared with the subject of tokens as it is, and `"bob "` next to `bob` would be
  two accounts for one person. A group `displayName` is stored as it was sent, because the
  group → role mapping compares it exactly.
- Text with a character that UTF-8 cannot hold is a `400` anywhere in a body.
- A user or group that an earlier version stored under such a name keeps working: you can read,
  update and delete it, and it stays in the lists. After a delete, such a `userName` stays blocked,
  and creating an active user with it is a `400`.
- A name never stops access from being taken away. A `PUT` or `PATCH` with `active: false` is not
  refused because of a stored `userName`. A create with `active: false` under a refused `userName`
  is a `400` and stores no user, but first it revokes the roles and memberships of that exact name
  and blocks its tokens and API keys (`409` and no change for the last admin). A group `PUT` with a
  refused new `displayName` (an empty one too) that removes a member is applied, and the group keeps
  its stored name.
- A stored name that is not UTF-8 text is shown with escapes such as `\xed` in the lists only:
  reading, changing or deleting that one user or group by its id answers `500`.

### De-provisioning semantics

- `active` may also be the text `"False"` or `"True"`, in any letter case.
- `active: false` (or `DELETE`) revokes **all** of the subject's
  `role_assignments` rows immediately — the same table `nova server
  assign-role` writes; the `userName` is the auth subject. Sending it again for an
  inactive user revokes what was given since. So does creating a user with
  `active: false` whose `userName` already has roles.
- It also removes **all** of the subject's workspace and organization
  memberships, each audited as `revoke_membership`. Reactivation does not put
  them back; grant them again. (**Experimental.**)
- De-provisioning matches a credential when its subject (the `sub` of a token, the
  owner of an API key) equals the SCIM `userName`, or, for a subject that is no
  stored `userName`, the SCIM `externalId` (below).
  Users deactivated before memberships were removed this way keep their old
  memberships until you remove them.
- `active: false` also makes every OIDC token whose `sub` is that `userName`,
  every offline token (`nova server issue-token`) and every API key (`nova server
  api-key create`) whose subject or owner is that `userName` fail with `401`,
  including credentials minted with their own roles, which never read
  `role_assignments`. Re-activating the user
  (`active: true`) makes them valid again until they expire; revoke them with
  `nova server revoke-token` or `nova server api-key revoke` if they should
  stay dead.
- Some identity providers put another value than the `userName` in `sub`, and
  roles and API keys are then given to that value. An OIDC token, offline token or
  API key whose subject is no stored `userName` is also refused when every user
  with that `externalId` is deactivated or deleted; an active user with the same
  `externalId` lets it through. Both matches are exact. Have the IdP send the
  value it puts in `sub` as `externalId`; a `PUT` without `externalId` clears it
  and the link with it. If `sub` is neither value, the server cannot link the
  two, so disable the account at the IdP as well. A user deleted before this
  match existed left no `externalId` behind. (**Experimental.**)
- A hard `DELETE` blocks the subject the same way: it leaves a tombstone row
  (table `scim_user_tombstones`, created with the other SCIM tables), so the
  deleted `userName`'s OIDC tokens, offline tokens and API keys keep failing with `401`.
  Creating a User with the same `userName` again clears the tombstone; the new
  user's `active` flag then decides.
  A user deleted by an older server left no tombstone: `nova server start` writes
  the missing ones from the `user.delete` audit events each time it starts (it
  logs a warning with the count). A delete whose audit event is not in the
  registry cannot be recovered; revoke that subject's keys and tokens yourself.
- If the SCIM tables cannot be read, OIDC tokens, offline tokens and API keys
  are refused (`503`) rather than let through. A registry that never used SCIM is not
  touched: the check is read-only and creates no tables.
- The ADR-0060 **last-admin lockout guard** applies: a SCIM deprovision that
  would remove the last admin (with no OIDC configured in the server YAML) is refused
  with a SCIM `409` and *nothing* is mutated — the user stays active and
  keeps its roles. The same holds for a Group `PATCH`, `PUT` or `DELETE` whose
  membership change would revoke the last admin: it is refused with `409`
  before the group changes, and for creating the last admin as an inactive user.
  An admin role given to a user's `externalId` counts too: a deactivation, delete,
  inactive create or `externalId` change that would refuse the only admin that way
  is the same `409`.
  A `PATCH` applies all of its operations or none.
  The admin role of a de-provisioned subject does not count as another admin, and
  revoking it is never refused.
- Every mutation appends an event (`user.create` / `user.update` /
  `user.deactivate` / `user.delete`, with `roles_before`/`roles_after`) to
  the append-only `scim_audit_events` table.
- PII minimization: only `userName`, `active`, `externalId`, `displayName`
  and `emails` are stored. Other wire attributes (enterprise extension,
  addresses, phone numbers, …) are never persisted. They are accepted and dropped,
  except a key that could be a misspelt `active` or `members`: see the table above.

### Group → role mapping (shipped, experimental)

Groups → role mapping (`/scim/v2/Groups`, ADR-0139 P3 / ADR-0190) is
implemented: the `Groups` resource supports POST/GET/list/PATCH/PUT
(full-replace)/DELETE, and group membership maps to RBAC roles via
`nova server scim-map-group <group> <role>` (`--list` / `--remove` supported).
Provisioning events are inspectable with `nova server list-scim-events`. Roles
may still also be assigned via `nova server assign-role` or OIDC claims; SCIM
manages the user lifecycle and *revokes* roles on deprovision.

**Not implemented yet (planned):** the `nova server issue-scim-token` CLI
command — provision the SCIM bearer token via `$NOVAFABRIC_SCIM_TOKEN` for now.

---

## Config file reference

The config file is `~/.config/novafabric/server.yaml`, or the file passed with
`nova server start --config <path>` — there is no other search path.
(`NOVAFABRIC_SERVER_CONFIG` is set internally to hand the path to `--workers`
child processes; do not set it yourself — `nova server start` overwrites it, or
clears an inherited value when `--config` is absent, so every worker loads the
same file as the parent.) Keys are top-level; the main ones, with
their defaults:

```yaml
backend: sqlite          # "sqlite" (default) or "postgres"
db_path: null            # SQLite registry for every server table (orgs, workspaces, roles,
                         # API keys, SCIM, usage, webhooks); null = $NOVAFABRIC_HOME/registry.db
host: "127.0.0.1"
port: 7433

oidc:                    # on when BOTH are set
  issuer_url: ""
  audience: ""

tls:                     # first-party listener TLS (ADR-0241)
  enabled: false
  cert_path: null
  key_path: null         # must be mode 0600 — the server refuses otherwise

scim:
  enabled: false         # SCIM 2.0 provisioning (ADR-0139, experimental).
  group_role_map: {}     # Also requires $NOVAFABRIC_SCIM_TOKEN (env only).

rate_limits:             # API rate limiting + storage quotas (ADR-0179, experimental)
  enabled: false         # disabled by default — limiter is fully inert when false
  ingest: { rate: 100, burst: 200 }   # tokens/sec + burst capacity per class
  read:   { rate: 50,  burst: 100 }
  admin:  { rate: 10,  burst: 20 }
  audit_threshold_rejections: 100     # rejections/window that raise an audit event
  audit_window_seconds: 60
  quota:                 # storage quotas (warn-then-reject); absent block ⇒ no checks
    max_capsules_soft: 0 # 0 = unlimited
    max_capsules_hard: 0
    max_bytes_soft: 0
    max_bytes_hard: 0

observability:           # self-observability surface (ADR-0182, experimental)
  metrics_exempt: false  # true serves /metrics without auth (loopback/isolated only)
  self_tracing: false    # opt-in; one OTel span per request, never leaves the deployment
  self_tracing_endpoint: null  # OTLP/HTTP traces URL; null = local serve OTLP ingest
```

Further blocks, each documented with its feature: `capsule_store` and `ingest`
(below), `saml`,
`bulk`, `usage`, `api_keys`, `pagination`, `webhooks`, `step_up`; and the
acknowledgement flags `insecure_no_auth`, `i_know_this_is_public`,
`i_accept_shared_capsule_store`, `demo_device_grant`. There are no `workers`,
`base_url`, `log_level` or `otel_endpoint` keys — worker count is the
`--workers` flag. An unknown key under `tls`, `step_up` or `api_keys`, or a
near-miss of one of those names, stops the server; any other unknown key is
ignored with a warning in the log. TLS paths or a step-up age without the block's
`enabled` stop it too: see the
[server admin guide](server-admin-guide.md).

**Environment overrides** are a fixed list, not one per key. The main ones:
`NOVAFABRIC_SERVER_HOST`, `NOVAFABRIC_SERVER_PORT`, `NOVAFABRIC_SERVER_BACKEND`,
`NOVAFABRIC_SERVER_DB_PATH`, `NOVAFABRIC_SERVER_SCIM_ENABLED`,
`NOVAFABRIC_SERVER_METRICS_EXEMPT`, `NOVAFABRIC_SERVER_RATE_LIMITS_ENABLED`, the
`NOVAFABRIC_SERVER_INGEST_*`, `NOVAFABRIC_SERVER_USAGE_*` and
`NOVAFABRIC_SERVER_WEBHOOKS_*` families, `NOVAFABRIC_SERVER_STEP_UP_ENABLED`,
`NOVAFABRIC_SERVER_INSECURE_NO_AUTH`, `NOVAFABRIC_SERVER_I_KNOW_THIS_IS_PUBLIC`,
`NOVAFABRIC_SERVER_I_ACCEPT_SHARED_CAPSULE_STORE`,
`NOVAFABRIC_SERVER_DEMO_DEVICE_GRANT`,
`NOVAFABRIC_SERVER_REPLAYS_ALLOW_MOCKED` (full list: `_apply_env_overrides` in
`src/novafabric/server/config.py`).

**Secrets come from the environment only:** `NOVAFABRIC_POSTGRES_DSN`,
`NOVAFABRIC_OFFLINE_KEY_PATH`, `NOVAFABRIC_SCIM_TOKEN`, `NOVAFABRIC_SERVER_TOKEN`
(pins the local bearer token). If you put `postgres_dsn`, `offline_key_path`, `scim_token` or `local_token` in the YAML file it is
ignored, and the server logs a warning naming the key.

---

## Uploads are not secret-scanned (works today)

`POST /v0/capsules` stores the files of a capsule as the client sent them. The server runs
no secret scan, redacts nothing, and neither requires nor reads `redaction-proof.json`.
This holds for both capsule stores. The S3 store also requires a seal that verifies, which
shows the files are unchanged since signing, not that they were scanned. A server-side
scan on upload is not built.

Secret scanning is the producer's step: NovaFabric capture scans and redacts on the client
([what the scanner does not detect](../architecture/run-capsule.md#what-the-scanner-detects-and-what-it-does-not)).
A capsule made or changed by other means is stored as it is, and the content-search index
built at upload takes its text as it is. So give the `writer` role only to clients you
trust to redact, and protect the capsule store and the server database as data that may
hold secrets.

---

## S3 capsule store (experimental)

> **Status: experimental.** Off by default: a server keeps capsules in its
> capsule directory. The S3 store covers upload, get, list, evidence export and
> seal verification, for one organization. It is not a high-availability,
> multi-replica or legal-retention feature. It sets no Object Lock itself; with
> `require_object_lock: true` it checks the retention your bucket applies.

The server can keep accepted capsules in an S3-compatible bucket you operate.
The bucket must exist, and the service must honour conditional create
(`If-None-Match: *`): the server checks this at start-up and refuses to start
otherwise. `boto3` comes with the `worm-s3` or `scale` extra; neither the
`server` extra nor the release image includes it.

```yaml
capsule_store:
  backend: s3                  # default: filesystem
  bucket: nova-capsules        # required
  prefix: nova                 # key prefix inside the bucket
  endpoint_url: https://s3.example.org   # omit for AWS S3
  allow_insecure_endpoint: false         # plain http is otherwise loopback only
  require_object_lock: false             # true: refuse a bucket or a write without COMPLIANCE retention
  max_concurrent_downloads: 16           # downloaded capsules held at once, per worker (1-256)
```

Env overrides: `NOVAFABRIC_SERVER_CAPSULE_STORE_BACKEND`, `_BUCKET`, `_PREFIX`,
`_ENDPOINT_URL`, `_REQUIRE_OBJECT_LOCK`, `_MAX_CONCURRENT_DOWNLOADS` and
`NOVAFABRIC_SERVER_CAPSULE_STORE_ALLOW_INSECURE_ENDPOINT`
(it allows plain http beyond loopback). `NOVA_S3_*` variables never select this store. Credentials come from the usual AWS environment variables,
files or instance role, never from the config file. The server needs to list,
read and write objects under the prefix.

**Rotating credentials.** The server leaves renewal to the AWS SDK. Credentials
that carry an expiry (an instance or workload role, `credential_process` with
`Expiration`) are renewed by the SDK without a restart. Treat static keys, from
environment variables or a credentials file, as read once: restart the server
after you rotate them. While the store refuses the credentials, requests that
need it answer `503 capsule_store_unavailable`, a server does not start, and
nothing is served from the local capsule directory. NovaFabric tests this
against an in-process stand-in, not against a real S3 service or the SDK's own
renewal.

What changes with `backend: s3`:

- **Only sealed capsules** are accepted. An upload without a seal that verifies
  is `422 capsule_not_sealed`; the filesystem store would keep it and answer
  `seal_invalid: true`. The list does not check seals: no `seal_invalid` there.
- **A manifest that could not be served later** is refused with `400` before
  anything is written: a `capsule.yaml` that is unreadable or over 16 MiB.
- A `201` means every file was written, read back and compared, and the commit
  object was created. A stored run id is never overwritten; a second upload of
  it is `409`, also when the content is the same.
- A get downloads the capsule into a temporary directory and checks every size
  and digest, the run id and the seal. A failed check is
  `500 capsule_integrity_failed`.
- The list downloads no capsule, so it checks less than a get. It shows a capsule
  as `unreadable` when its commit cannot be read, or names a file that the bucket
  no longer lists at that size; putting the same bytes back under the same key
  restores the row. A child capsule whose parent is in that state is treated as
  having no stored parent. A file changed in place at the same size, or a broken
  seal, is **not** seen by the list: only a get, an export or a seal
  verification finds it. Each list request lists all commits and file objects
  under the prefix (one request to the store per 1,000 objects).
- A store that does not answer is `503 capsule_store_unavailable`. Nothing is
  read from or written to the local capsule directory instead.
- **Evidence export** (`POST /v0/evidence`) and **seal verification**
  (`POST /v0/seal/{capsule_id}/verify`) work on the same temporary, checked copy
  as a get, which is removed when the request ends, also on an error. Their
  answer for a capsule equals the filesystem server's, apart from the bundle's
  own id, time and signature. A store that does not answer is `503`, a stored
  capsule that fails a check is `500 capsule_integrity_failed`, and no bundle is
  written in either case. A capsule that is not stored is `404` for an export
  and `exit_code` 10 for a verification, as on the filesystem. The whole capsule
  is downloaded for each request.
- **Downloads are bounded.** A get, an export or a seal verification holds one of
  `max_concurrent_downloads` slots from its first read of the bucket until its
  temporary copy is removed, also when it fails. With every slot taken, the next
  one is `503 server_busy` with `Retry-After: 5`; there is no queue. The limit is
  per server process. It does not cover the list, and it bounds the number of
  copies, not their size. Env override:
  `NOVAFABRIC_SERVER_CAPSULE_STORE_MAX_CONCURRENT_DOWNLOADS`.
- **Temporary copies of a killed server.** A request removes its copy when it
  ends. A copy that a killed process left in the spool directory of the capsule
  directory is removed at a later server start, once it is more than an hour
  old.
- **Asset promotion does not read the bucket.** The count of unsafe redaction
  skips that a promotion gives the policy is taken from the local capsule
  directory only. For a consuming capsule that is only in the bucket, the count
  is unknown (`unsafe_skips` is `null`).
- **Refused with `501 unsupported_with_object_store`:** delete and bulk delete,
  score submission, replay, registration suggestions and usage reports.
- The server refuses to start with storage quotas or usage metering configured,
  or with more than one organization. While running, `POST /v0/orgs` for a second
  organization is refused with `501 unsupported_with_object_store`. The bucket is
  not partitioned by organization, so this is the only isolation between tenants.
- Capsules already in the capsule directory are **not** migrated and are not
  listed. Switching back to `filesystem` does not copy bucket capsules back.
- The list index is a second SQLite file beside `db_path`. It is derived: you can
  delete it and it is rebuilt from the bucket.
- **`require_object_lock: true`** (`NOVAFABRIC_SERVER_CAPSULE_STORE_REQUIRE_OBJECT_LOCK`)
  makes the server check retention instead of assuming it. The server **sets no
  lock itself**: create the bucket with Object Lock and a COMPLIANCE default
  retention rule. At start-up the server refuses a bucket without Object Lock,
  with GOVERNANCE or with no default retention, before it writes anything. On
  each publish it reads back every file and the commit object: unless S3 reports
  COMPLIANCE retention that has not ended, the answer is `503`, never `201`. A
  file without retention is never committed. If only the commit object lacks it,
  the capsule is already stored and visible, the answer is still `503`, and a
  retry is `409`. The start-up probe object cannot be deleted from a locked
  bucket and stays until its retention ends. Whether a given S3-compatible
  service reports Object Lock correctly is **not assumed**: test yours. The
  option is refused with `backend: filesystem`. It is not a legal retention
  guarantee.
- **IAM for `require_object_lock`.** Beyond list, read and write, the server's
  identity needs `s3:GetBucketObjectLockConfiguration` (the start-up check) and
  `s3:GetObjectRetention` (the check after each write). The server removes no
  object version, so it needs no `s3:DeleteObjectVersion`; a write it cannot
  confirm as locked is answered `503` and the object stays in the bucket.
- Back up the bucket yourself: `nova backup` does not read it.

### Files left by an interrupted upload

An upload writes its files first and its commit object last. If it stops in between, the files
stay under `<prefix>/blobs/<run_id>/` without a commit. They are never served. No `nova` command
lists or removes them (**planned**). The server does not delete them when an upload fails: a file's
key carries its SHA-256, so another upload of the same files, such as a client's retry, may name
them in its commit. A failed upload logs `capsule_store_publish_failed` with the folder, and one
that lost to another upload of the same run id logs `capsule_store_publish_lost`. This script lists
the runs that have no commit; it only reads, with the same credentials as the server, and needs
list access only:

```python
from datetime import datetime, timedelta, timezone

import boto3

BUCKET = "nova-capsules"
PREFIX = "nova/"  # the configured prefix and a slash; "" when none is configured
ENDPOINT = None   # the configured endpoint_url, if any

s3 = boto3.client("s3", endpoint_url=ENDPOINT)


def objects(folder):
    pages = s3.get_paginator("list_objects_v2")
    for page in pages.paginate(Bucket=BUCKET, Prefix=PREFIX + folder):
        yield from page.get("Contents", [])


# The files first, then the commits: an upload that finishes in between is not reported.
runs = {}
for item in objects("blobs/"):
    run_id = item["Key"][len(PREFIX + "blobs/"):].split("/")[0]
    runs.setdefault(run_id, []).append(item)
committed = {
    item["Key"][len(PREFIX + "commits/"):].removesuffix(".json") for item in objects("commits/")
}

day_ago = datetime.now(timezone.utc) - timedelta(hours=24)
for run_id, items in sorted(runs.items()):
    if run_id not in committed and max(i["LastModified"] for i in items) < day_ago:
        print(run_id, len(items), "files", sum(i["Size"] for i in items), "bytes")
```

- A run with a file newer than 24 hours is skipped: its upload may still be running.
- If a listing fails, the script stops with the error and prints no run. Do not act on part of a list.
- It does not find surplus files of a run that **was** committed, for example from a second upload
  of the same run id that lost the race.
- It is a report, not a delete list. Before you remove anything by hand, check that the run id is
  not in use, and expect a bucket with Object Lock to keep the files until their retention ends.

---

## Ingest limits (experimental)

> **Status: experimental** — ADR-0203 P1
> (spec). Applies to
> `POST /v0/capsules` only; local-first commands are untouched.

The capsule-upload route is bounded: the request body is size-capped, spooled
to disk in 1 MiB chunks (peak memory per upload is O(chunk), not O(archive)),
extracted atomically via a temp directory + rename, and guarded against zip
bombs and `..`-traversal member names.

Config block (`server.ingest.*`, ADR-0029 conventions; all keys additive —
an absent block means the defaults below):

```yaml
ingest:
  max_upload_bytes: 268435456          # 256 MiB body cap → 413 payload_too_large
  max_inflight_upload_bytes: 1073741824  # 1 GiB of uploads in hand → 503 server_busy
  spool_chunk_bytes: 1048576           # 1 MiB read/decompress chunk (min 65536)
  zip_max_entries: 10000               # cap on members, and on directories → 422 zip_guard_violation
  zip_max_uncompressed_bytes: 2147483648  # 2 GiB decompressed-total cap
  zip_max_ratio: 100.0                 # compression-ratio cap (per member + total)
  max_concurrent_unpack: 16            # concurrent unpacks per worker (1-256)
```

Env overrides: `NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES`,
`NOVAFABRIC_SERVER_INGEST_MAX_INFLIGHT_UPLOAD_BYTES`,
`NOVAFABRIC_SERVER_INGEST_SPOOL_CHUNK_BYTES`,
`NOVAFABRIC_SERVER_INGEST_ZIP_MAX_ENTRIES`,
`NOVAFABRIC_SERVER_INGEST_ZIP_MAX_UNCOMPRESSED_BYTES`,
`NOVAFABRIC_SERVER_INGEST_ZIP_MAX_RATIO`,
`NOVAFABRIC_SERVER_INGEST_MAX_CONCURRENT_UNPACK`.

- **`max_concurrent_unpack`** (ADR-0262, **works today**) bounds how many capsules
  one worker unpacks at the same time. Unpacking is blocking CPU + disk work; until
  ADR-0262 it ran inline on the worker's event loop, so **each worker served exactly
  one upload at a time** and ingest capacity was `workers / service_time`. A 314-VM
  fleet measured the result: throughput pinned at 61.6 req/s, flat across a 9x span
  of offered load, p99 26.8 s — on a host at ~20% CPU. Nothing was lost (41,774
  uploads, 41,774 stored capsules) — it was slow, not lossy. The work now runs in the
  threadpool, and this key is the bound that keeps a higher concurrency from becoming
  unbounded concurrent extraction. **Raising it raises peak transient disk and memory
  proportionally** (see the transient-disk note below); lower it on a small host.

- Rejections use the standard error envelope: HTTP **413**
  `payload_too_large` (body over the cap; `details` carries
  `limit_bytes`/`received_bytes`) and HTTP **422** `zip_guard_violation`
  (`details.reason` is one of `entry_count`, `total_uncompressed`,
  `compression_ratio`, `unsafe_member_name`, `no_capsule_root`).
- When the server cannot store the upload, the answer is HTTP **507** `storage_full` (no
  space, no inode or a quota) or HTTP **503** `storage_not_writable` (a read-only volume, or
  its permissions), with `Retry-After`. Nothing is stored and nothing is left behind.
- The manifest the upload checks (`run_id`, parent, duplicate) is the one it
  stores: the member that lands at the capsule root, either `capsule.yaml` or
  `<dir>/capsule.yaml` when every member shares that one top-level directory.
  An archive with no such member is `422 no_capsule_root`, one where two members
  extract to `capsule.yaml` is `422 unsafe_member_name`, and one with no
  `capsule.yaml` anywhere is `400`.
- Any two members that extract to one path (a repeated name, or `a/x` beside
  `a/./x`), a member used as both a file and a directory (`a` and `a/x`), and a
  name too long for the filesystem are `422 unsafe_member_name`: nothing is
  silently overwritten. A member that is encrypted, corrupt (CRC mismatch, bad
  compressed data) or compressed with anything but deflate (stored members are
  accepted) is `400`, naming the member. In every case nothing is stored.
- A member name of more than 4,096 characters or 32 path segments is
  `422 unsafe_member_name`. An archive whose names make more directories than
  `zip_max_entries`, listed or not, is `422 entry_count`. Nothing is stored.
- An archive's central directory may take at most 512 bytes for each of `zip_max_entries`
  (5 MB with the default), checked before it is read; a larger one is `422 entry_count`.
- Uploads larger than 256 MiB now require explicit operator config — raise
  `max_upload_bytes`, or set any key to `0` to disable that limit
  (escape hatch, discouraged).
- Transient disk: up to `max_upload_bytes` (spool) plus the decompressed size
  (temp extract dir) per in-flight upload, under
  `<capsule_dir>/.ingest-tmp/`; both are removed on every exit path. The uploads
  in hand together are bounded by `max_inflight_upload_bytes`
  ([request bodies in hand](../operator-guide.md#request-bodies-in-hand-nova-server)). Since
  ADR-0262 a worker can have up to `max_concurrent_unpack` extractions in flight,
  so size the volume for that multiple.

**Recommended (normative, ADR-0203 D4):** for any non-loopback deployment,
also enable the [ADR-0179](../decisions.md)
request-rate limiter — it stays opt-in and off by default:

```yaml
rate_limits:
  enabled: true    # shipped ingest budget: 100 req/s, burst 200
```

A reverse-proxy body cap (e.g. nginx `client_max_body_size`) is a sensible
*additional* layer, but NovaFabric is safe as shipped without one.

---

## Migration from local to shared Postgres

Full walkthrough:

```bash
# 1. Install the server extra
pip install 'novafabric[server]'

# 2. Provision Postgres and create the novafabric database
createdb novafabric

# 3. Create the schemas (registry track + MetadataStore track)
export NOVAFABRIC_POSTGRES_DSN="postgresql://user:pass@localhost/novafabric"
export NOVAFABRIC_METADATA_DSN="$NOVAFABRIC_POSTGRES_DSN"
nova db upgrade --track registry --backend postgres
nova db upgrade --backend postgres

# 4. Migrate existing SQLite data (idempotent)
nova migrate-to-postgres \
  --source ~/.novafabric/registry.db \
  --target "postgresql://user:pass@localhost/novafabric" \
  --log ~/migration.jsonl

# 5. Verify row counts match
nova doctor --check-storage --backend postgres \
  --postgres-dsn "postgresql://user:pass@localhost/novafabric"

# 6. Switch the server to Postgres (reads NOVAFABRIC_POSTGRES_DSN from step 3)
nova server start --backend postgres

# 7. Confirm the server is healthy
nova doctor --check-storage --backend postgres
```

The migration never deletes or modifies the SQLite file. **Keep it: the server still
reads and writes `registry.db` after step 6**, and the Postgres copy is not updated
([What is stored where](#what-is-stored-where)). To move the server to another host, move
its `registry.db` and capsule directory too.

Postgres-to-SQLite downgrade migration is explicitly not supported per
[ADR-0016](../decisions.md).
