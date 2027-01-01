# NovaFabric Helm chart

Deploys NovaFabric with a Postgres metadata store, in one of two modes. In server mode the
`/v0` data stays in SQLite and the capsule directory on the persistent volume
([what is stored where](../../../docs/ops/server-deployment.md#what-is-stored-where)):
`nova server start` — the multi-user OIDC/RBAC REST API (`mode: server`, the
default since v0.102.0) — or `nova serve`, the experimental dashboard
(`mode: dashboard`, see below).

> Status: **experimental.** Server mode runs the authenticated REST API; harden
> the access model (TLS at the ingress, OIDC) before exposing it publicly.

## Install

The bundled evaluation Postgres has **no default password**: `helm install` refuses to render
until you choose one. Generate it once and keep it (a later `helm upgrade` must pass the same
value; see [Database password](#database-password)).

From the published OCI chart (pushed to GHCR by the release workflow):

```bash
helm install nova oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> \
  --set postgres.auth.password=$(openssl rand -hex 32)
```

From a checkout of the repo:

```bash
helm install nova deploy/helm/novafabric \
  --set postgres.auth.password=$(openssl rand -hex 32)
```

## Database password

**Works today.** `postgres.auth.password` is empty by default, so no two installs share a
database password. With the bundled Postgres enabled (`postgres.enabled: true`, the default),
`helm template`, `helm install` and `helm upgrade` fail with the fix unless one of these is set:

- `postgres.auth.password`, for example `--set postgres.auth.password=$(openssl rand -hex 32)`.
  The chart stores it in the `<release>-novafabric-db` Secret, and Helm keeps it in the release
  record (`helm get values`).
- `postgres.auth.existingSecret`: the name of a Secret you created
  (`kubectl create secret generic nova-pg --from-literal=password=<password>`), with the key in
  `postgres.auth.existingSecretPasswordKey` (default `password`). No chart-managed Secret is
  rendered and the password stays out of the release record. Setting both is refused.
- `postgres.enabled=false`, with an external database (`externalDatabase.*`).

The chart does not generate a password for you: Helm's `lookup` returns nothing under
`helm template`, `--dry-run` and most GitOps tools, so a generated password would change on
every render.

**Upgrading an install that used the old default.** Set `postgres.auth.password` to the
password the database already has, which is `nova` if you never changed it:

```bash
helm upgrade nova deploy/helm/novafabric -f <your values file> \
  --set postgres.auth.password=nova --set upgradeAcknowledged=true
```

Charts up to 0.129.0 need `upgradeAcknowledged: true` on every `helm upgrade`, here or in your values
file. A later chart needs it only when the running Deployment is older than chart 0.102.0 or cannot
be read (`helm template`, a client-side dry run). Without it the render stops with
`Refusing to upgrade`.

Postgres applies `POSTGRES_PASSWORD` only when it first creates its data directory. A new value
in the chart changes the Secret but not the database, and the server can then no longer log in.
To move off `nova`, change it inside Postgres first (psql prompts for the new password and does
not echo it):

```bash
kubectl exec -it deploy/nova-novafabric-postgres -- \
  psql --username=nova --dbname=nova --command='\password nova'
```

then `helm upgrade` with the same new value in `postgres.auth.password` and restart the
NovaFabric pod (`kubectl rollout restart deploy/nova-novafabric`).

Then port-forward and call the API. In a container the local bearer token is
not printed to the logs (only a fingerprint); read it from the pod:

```bash
kubectl port-forward svc/nova-novafabric 4321:4321
TOKEN=$(kubectl exec svc/nova-novafabric -- sh -c 'cat "$NOVAFABRIC_HOME/.server-token"')
curl -H "Authorization: Bearer $TOKEN" http://localhost:4321/v0/version
```

## Production values

**Status: experimental** (the chart as a whole). [`values-production.yaml`](values-production.yaml)
is a layered starting point for a production install. Use it on top of the stock values; it
needs two values you supply:

```bash
kubectl create secret generic nova-db --from-literal=password='<db password>'
helm install nova deploy/helm/novafabric \
  -f deploy/helm/novafabric/values-production.yaml \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.existingSecret=nova-db
```

From the published OCI chart, `helm pull oci://ghcr.io/mskazemi/charts/novafabric --version <X.Y.Z> --untar`
gives you the same file at `novafabric/values-production.yaml`.

What it sets (each item **works today** at render time; CI renders the file with real Helm in
the `release-toolchain` workflow, but no CI job installs the chart with this file. The
[Kind job](#ci-kind-install-upgrade-rollback-and-reinstall) installs the chart in server mode with
an external database and a Secret, set by its own values):

| Concern | Setting |
|---|---|
| Component | `mode: server` (`nova server start`, auth on); `serve.insecure: false` |
| Database | `postgres.enabled: false` — no bundled evaluation Postgres |
| Secrets | `externalDatabase.requireExistingSecret: true` — `helm template` **refuses** to render when `existingSecret` is empty, when `postgres.enabled=true`, or when `externalDatabase.password` is set. No chart-managed Secret is rendered. |
| Container | non-root uid/gid 1000, `readOnlyRootFilesystem: true`, `allowPrivilegeEscalation: false`, all capabilities dropped, `privileged: false`, seccomp `RuntimeDefault` (pod and container) |
| API token | `serviceAccount.automount: false` — no Kubernetes API token is mounted (NovaFabric never calls the Kubernetes API) |
| Network | `networkPolicy.enabled: true` — an ingress-only NetworkPolicy: the pod accepts traffic on its HTTP port only. `networkPolicy.ingressFrom: []` admits any source on that port; narrow it to your ingress controller. Enforced only by a CNI plugin that implements NetworkPolicy. The policy is checked by rendering it (`helm template` tests and the `release-toolchain` render); no CI job verifies its enforcement in a live cluster. |
| Image | `image.digest: ""` — set it to the release's `sha256:` digest to pin by content (the file cannot carry one; the digest differs per release) |
| Writable paths | `/data` (PVC) and an `emptyDir` at `/tmp` (`tmpVolume.sizeLimit: 1Gi`) in both the app and the migration container. In every install the audit log (`NOVAFABRIC_AUDIT_LOG_PATH=/data/audit/audit.jsonl`), signing keyring (`NOVAFABRIC_KEYRING_DIR=/data/keyring`) and saved views (`NOVAFABRIC_VIEWS_DIR=/data/nova/views`) are on the data volume; an `extraEnv` entry of the same name replaces the path. |
| Resources | requests `250m` CPU / `512Mi`, limit `2Gi` memory, no CPU limit — estimates, not benchmarks ([sizing guide](../../../docs/ops/sizing-guide.md)) |
| Persistence | PVC on, `20Gi` starting size |
| Probes | unchanged from the chart: `/readyz` (readiness) and `/livez` (liveness) |
| Exposure | `ingress.enabled: false`, Service `ClusterIP` |

What it does **not** provide, and you must:

- **TLS and ingress.** No ingress is created. Add your own `ingress:` block with a `tls:` entry,
  or put the Service behind your gateway. Leave response compression off there for `/api`
  ([why](../../../docs/operator-guide.md#connections-and-clients)).
- **OIDC.** Configured only through the `oidc:` block of a `server.yaml`. Mount one from a
  Secret with `extraVolumes` / `extraVolumeMounts` at
  `/home/nova/.config/novafabric/server.yaml` (the image user's default config path; the
  commented example in the file has not been exercised in a cluster by this repository).
  Without it the server runs in local-token mode, auth still on.
- **Narrower network policy.** The chart's policy restricts ingress to the HTTP port only.
  Set `networkPolicy.ingressFrom` to the peers that should reach it; egress (DNS, Postgres, the
  OIDC issuer) is not restricted by the chart.
- **Postgres operations** — backups, HA, and rotating the password (update the Secret, then
  `kubectl rollout restart deploy/<release>-novafabric`; the pod reads it at start). Backup
  commands for the chart, including where the temporary files go:
  [Backup & Restore §1.9](../../../docs/ops/backup-restore.md#19-kubernetes-helm-chart).
- **Upgrades.** An upgrade from a chart older than 0.102.0 refuses until `upgradeAcknowledged: true`
  is set (ADR-0230 D5; the refusal message lists the values, and the database password section says
  when else the chart asks). This file changes none of that.

## Google Kubernetes Engine values (experimental, not run on GKE)

[`values-gke.yaml`](values-gke.yaml) is an optional overlay on top of the
[production values](#production-values). This project has not installed the chart on GKE, on
Autopilot or Standard: the overlay is checked by rendering it, and CI's cluster tests run on
Kind only. It sets three things:

| Setting | Why |
|---|---|
| `persistence.storageClass: standard-rwo` | GKE's balanced persistent disk class, named so the volume type does not depend on the cluster's default. Its reclaim policy is `Delete` ([GKE: persistent volumes](https://cloud.google.com/kubernetes-engine/docs/concepts/persistent-volumes), retrieved 2026-12-19) |
| `service.type: ClusterIP` | No external load balancer |
| `ingress.enabled: false` | No public exposure |

You supply an existing cluster, a PostgreSQL the cluster can reach (no Cloud SQL instance has
been used with it) and the password Secret:

```bash
kubectl create namespace nova-gke
kubectl create secret generic nova-db -n nova-gke --from-literal=password='<db password>'
helm install -n nova-gke \
  -f deploy/helm/novafabric/values-production.yaml \
  -f deploy/helm/novafabric/values-gke.yaml \
  --set externalDatabase.host=<postgres host> \
  --set externalDatabase.existingSecret=nova-db \
  nova deploy/helm/novafabric
kubectl rollout status deploy/nova-novafabric -n nova-gke
kubectl port-forward svc/nova-novafabric 4321:4321 -n nova-gke   # then, in another shell:
curl -fsS http://127.0.0.1:4321/readyz
```

Before you rely on it:

- Nodes must be able to pull from `ghcr.io`; private nodes need outbound access such as Cloud NAT.
- The NetworkPolicy from the production values does nothing unless the cluster enforces network
  policies (GKE Dataplane V2 or the Calico add-on;
  [GKE: network policies](https://cloud.google.com/kubernetes-engine/docs/how-to/network-policy)).
- The chart configures no Google Cloud identity and no Cloud KMS key.
- To expose it with GKE Ingress you need the `kubernetes.io/ingress.class` annotation (`gce` or
  `gce-internal`): GKE Ingress ignores `ingress.className`, and an Ingress with neither creates an
  external load balancer ([GKE: Ingress](https://cloud.google.com/kubernetes-engine/docs/concepts/ingress)).
  TLS and load balancer health checks are yours and are not covered here.

A run on a real cluster creates billed resources and needs the
[real-provider test gate](../../../docs/ops/infrastructure-as-code.md#real-provider-test-gate)
first. Cleanup after a throwaway test with no evidence to keep:

```bash
helm uninstall -n nova-gke nova                      # the data PVC is kept
kubectl delete pvc nova-novafabric-data -n nova-gke      # deletes the disk and its capsules
gcloud compute disks list --project <project> --filter="name~^pvc-"
```

No disk of the test may remain in the list. Capsules are evidence: take and verify a
[backup](../../../docs/ops/backup-restore.md) before deleting a PVC that holds any. The cluster,
database and network you created for the test are yours to delete.

## Production: external Postgres (with `--set`)

The bundled Postgres is for evaluation only. For production, disable it and point
at a managed instance (or use `values-production.yaml` above, which also hardens the pod):

```bash
helm install nova deploy/helm/novafabric \
  --set postgres.enabled=false \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.username=nova \
  --set externalDatabase.database=nova \
  --set externalDatabase.existingSecret=nova-db \
  --set externalDatabase.existingSecretPasswordKey=password
```

## Server mode (multi-user REST API)

By default the chart runs `nova server start` — the multi-user REST API with
OIDC/RBAC (ADR-0230). `mode: dashboard` runs `nova serve` instead; that dashboard
is **not** read-only and has not been since v0.8 — it exposes irreversible
operations including `DELETE /api/runs/{id}` and `POST /api/compliance/pii/erase`.
A dashboard pod must bind `0.0.0.0` for its Service and probes to reach it, and
`nova serve` deliberately refuses a non-loopback bind without `--insecure`
(exit 2). So `mode: dashboard` needs `serve.insecure: true` plus
`serve.acknowledgeInsecureExposure: i-accept-serving-evidence-over-plain-http`
(and TLS terminated at the ingress); without them **`helm template` refuses to
render** instead of producing a pod that would crash-loop. In server mode auth is on by default:
configure OIDC with an `oidc:` block in a mounted `server.yaml` (there are no
OIDC environment variables), or a local token is generated; probes use `/readyz`
and `/livez`.

```bash
helm install nova deploy/helm/novafabric \
  --set mode=server \
  --set server.port=7433 \
  --set server.workers=4 \
  --set postgres.enabled=false \
  --set externalDatabase.host=my-pg.example.com \
  --set externalDatabase.existingSecret=nova-db
```

`server.workers > 1` requires Postgres (the CLI refuses SQLite across worker
processes). OIDC cannot be set through `extraEnv` — no OIDC environment variables
exist; mount a `server.yaml` with `extraVolumes` / `extraVolumeMounts` (see
[Production values](#production-values)).

## Key values

| Key | Default | Description |
|---|---|---|
| `image.repository` | `ghcr.io/mskazemi/novafabric` | Container image |
| `image.tag` | `""` (chart appVersion) | Image tag |
| `image.digest` | `""` | `sha256:<64 hex>`; when set the image is `repository:tag@digest` and is pulled by digest. A digest already in `image.tag` (`0.109.0@sha256:…`) still works alone, but `helm template` refuses the two together (the reference would carry two digests) |
| `serviceAccount.automount` | `false` | Mount a Kubernetes API token into the pod (ServiceAccount and pod spec) |
| `mode` | `server` | `server` (`nova server start`) or `dashboard` (`nova serve`) |
| `dbRevision` | `head` | Alembic revision the init container migrates to |
| `serve.port` | `4321` | Dashboard/API port (dashboard mode) |
| `serve.insecure` | `false` | Serve over HTTP with a shared token; requires `serve.acknowledgeInsecureExposure` |
| `serve.topology` / `serve.tv5` | `true` | Enable topology view / TV5 |
| `server.port` | `7433` | REST API port (server mode) |
| `server.workers` | `1` | uvicorn workers (server mode; `>1` needs Postgres) |
| `persistence.enabled` | `true` | PVC for `/data` (capsules + registry + KuzuDB) |
| `persistence.size` | `5Gi` | Data volume size |
| `persistence.keepOnUninstall` | `true` | Annotate the data PVC with `helm.sh/resource-policy: keep`, so `helm uninstall` leaves it in place; see [Uninstall](#uninstall) |
| `postgres.enabled` | `true` | Bundle a single-replica Postgres (eval only) |
| `postgres.image` | `postgres:16-alpine@sha256:…` | Pinned by tag and digest; equal to the Compose files' postgres image (a test checks it) |
| `postgres.auth.password` | `""` | Required while `postgres.enabled` unless `postgres.auth.existingSecret` is set; see [Database password](#database-password) |
| `postgres.auth.existingSecret` / `existingSecretPasswordKey` | `""` / `password` | Read the bundled Postgres password from a Secret you created |
| `postgres.persistence.keepOnUninstall` | `true` | The same for the bundled Postgres's PVC |
| `postgres.podSecurityContext` / `postgres.securityContext` | uid/gid/fsGroup 70, no capabilities | Security context of the bundled Postgres pod; set both to `null` to drop them |
| `externalDatabase.*` | — | External Postgres (used when `postgres.enabled=false`) |
| `externalDatabase.requireExistingSecret` | `false` | Refuse to render unless the DB password comes from `existingSecret` |
| `securityContext.readOnlyRootFilesystem` | `false` | When `true`, an `emptyDir` is mounted at `/tmp` |
| `tmpVolume.sizeLimit` | `""` | Size limit of that `/tmp` volume |
| `extraVolumes` / `extraVolumeMounts` | `[]` | Extra pod volumes / nova-container mounts (e.g. `server.yaml`) |
| `ingress.enabled` | `false` | Create an Ingress |
| `networkPolicy.enabled` | `false` | Ingress-only NetworkPolicy: HTTP port only, from `networkPolicy.ingressFrom` peers (empty = any source); with the bundled Postgres, only the NovaFabric pod may reach port 5432. Tested by rendering only; the Kind job does not enable it |
| `podDisruptionBudget.enabled` | `false` | PodDisruptionBudget with `maxUnavailable: 0` for the single pod: `kubectl drain` waits until you move the pod yourself (it also holds automated node upgrades) |
| `resources` | requests 100m/256Mi | Pod resources |

See [`values.yaml`](values.yaml) for the full list.

## Uninstall

Capsules are evidence: a volume left behind can be deleted later, a deleted one cannot be brought
back. So by default the chart marks both of its PVCs, the `/data` volume (capsules, registry,
KuzuDB) and the bundled Postgres's volume, with `helm.sh/resource-policy: keep`. Helm then skips
deleting them on `helm uninstall`, and on an upgrade or rollback that would remove them, for
example after setting `persistence.enabled=false`
([Helm: tell Helm not to uninstall a resource](https://helm.sh/docs/howto/charts_tips_and_tricks/#tell-helm-not-to-uninstall-a-resource)).

```bash
helm uninstall <release> -n <namespace>     # the Deployment, Services and Secrets go; the PVCs stay
kubectl get pvc -n <namespace>              # <release>-novafabric-data (and -postgres) remain
```

- **Install again and keep the data:** `helm install` the same release name into the same namespace,
  with the same database password (`postgres.auth.password` or `postgres.auth.existingSecret`):
  the chart's password Secret is removed with the release, and Postgres keeps the password already
  stored in its kept volume. Helm adopts the kept PVCs, and the server starts on the existing
  capsules and database. The kind smoke below checks this for the data PVC on every chart change;
  it runs with an external Postgres, so the bundled Postgres's PVC is checked only by rendering. A
  different release name creates new, empty volumes.
- **Delete the data too, deliberately:** take and verify a backup first
  ([backup and restore](../../../docs/ops/backup-restore.md)), then
  `kubectl delete pvc <release>-novafabric-data <release>-novafabric-postgres -n <namespace>`.
  Whether the underlying volume is then erased depends on its StorageClass's reclaim policy.
  Or set `persistence.keepOnUninstall=false` (and `postgres.persistence.keepOnUninstall=false`)
  with `helm upgrade` before you uninstall.
- **A release installed with an earlier chart** carries no such annotation: run `helm upgrade` to
  this chart before you uninstall it.
- A kept PVC is no longer managed by Helm. Helm's documentation warns that
  `helm install --replace` on an uninstalled release with kept resources can fail; install afresh
  instead.

## Values schema

**Works today.** [`values.schema.json`](values.schema.json) is checked by Helm before it renders
anything (`helm lint`, `helm template`, `helm install`, `helm upgrade`). It rejects values of the
wrong type or outside a fixed set, for example `mode: Server`, a quoted `"false"` for a boolean
(a non-empty string is *true* in a Go template), a malformed `image.digest`, or
`server.workers: 0`. Unknown keys are allowed, except inside `networkPolicy` and
`externalDatabase` and as a misspelling of `networkPolicy` (`networkpolicy:`): Helm would ignore them
and leave the protection off. The security posture itself (no plain-HTTP
dashboard without the acknowledgement, the database password only from a Secret when
`externalDatabase.requireExistingSecret` is set) is enforced by the render-time guards described
above, which print how to fix the values.

**The rendered manifests are checked too (works today).** On every pull request that touches the
chart, `release-toolchain.yml` renders it with seven value sets that together reach every template
file:
- stock values;
- `values-production.yaml`;
- every optional resource, once with the bundled Postgres and once with an external one;
- the acknowledged dashboard mode;
- two sets that switch on the remaining optional branches: image pull secrets, an existing
  ServiceAccount, an image digest, the read-only root's `/tmp`, extra volumes, scheduling fields,
  an existing Postgres Secret, and the Secret the chart makes for an external-database password.

It then validates each resource with [kubeconform](https://github.com/yannh/kubeconform) in strict
mode against the Kubernetes 1.37.0 API schemas, the version of the node image `helm-kind.yml` pins
(`kindest/node:v1.37.0` by digest, Kind v0.33.0); a test keeps the two equal. An unknown field, a
wrong type or a missing required field fails the pull request. The steps are in
[`scripts/chart_schema_check.sh`](../../../scripts/chart_schema_check.sh).

## CI: Kind install, upgrade, rollback and reinstall

**Status: experimental** (the job is new). The
[`helm-kind.yml`](../../../.github/workflows/helm-kind.yml) workflow installs this chart into a
throwaway [Kind](https://kind.sigs.k8s.io/) cluster on a GitHub-hosted `ubuntu-24.04` runner.
It runs on pull requests that touch `deploy/helm/**`, `src/novafabric/server/**`, the
migrations (`alembic/**`, `src/novafabric/migrations/**`), `src/novafabric/metadata_store/**`,
`pyproject.toml`, `uv.lock`, `deploy/docker/Dockerfile` or the workflow itself, nightly, and on
demand. No external cluster, registry login or paid account is involved, and nothing is pushed.

The steps live in [`scripts/helm_kind_smoke.sh`](../../../scripts/helm_kind_smoke.sh):

1. Build the image from the pull request's tree and copy it into the Kind node
   (`kind load docker-image`; the chart uses it with `pullPolicy: Never`).
2. Generate a random API token and database password and store them as Kubernetes Secrets. They
   are never printed or passed on a command line, and the job masks them in its log.
3. Start a throwaway Postgres that reads that password, then install the chart in server mode
   with `postgres.enabled=false`, `externalDatabase.existingSecret` and the token pinned through
   `extraEnv` (`NOVAFABRIC_SERVER_TOKEN` from the Secret). Before installing, it checks that the
   rendered manifest contains no chart-managed Secret and no bundled Postgres.
4. Smoke the API through `kubectl port-forward`: `/livez` and `/readyz` return 200,
   `GET /v0/version` returns 200 with the token and 401/403 without a token or with a wrong one.
   `GET /metrics` returns 200; it is the call that opens the MetadataStore for a tenant-less local
   token. The script then checks in Postgres that the one database carries a registry-track
   Alembic stamp (`p…`) and the four MetadataStore tables, created by the server's lazy
   bootstrap with row-level security forced. The job uses the chart's own migration step and
   database layout; it adds no CI-only migration or DSN override.
5. `helm upgrade` with a changed value (`resources.requests.memory`, plus
   `upgradeAcknowledged: true`), check the Deployment picked it up, smoke again, and check that
   the data PVC and a marker file written to it survived.
6. `helm rollback` to revision 1, check the value is back, smoke again and repeat the PVC check.
7. `helm uninstall`, then check that the Deployment is gone and the data PVC is still there with
   the same UID ([Uninstall](#uninstall)).
8. `helm install` the same release again, then check that it adopted the kept PVC (same UID, the
   marker file still there) and smoke again.
9. Check that neither generated value appears in any container log, `helm get values --all` or
   `helm get manifest`.

A second lifecycle then runs in its own namespace (`upgrade-from-published`):

1. Find the newest published `vX.Y.Z` release (drafts and pre-releases excluded, and nothing
   older than 0.110.0: every earlier stock chart crash-loops in server mode on one database), `helm pull`
   its chart from `oci://ghcr.io/mskazemi/charts/novafabric`, and install it with its published
   image `ghcr.io/mskazemi/novafabric:X.Y.Z`. The Kind node pulls both anonymously.
2. Smoke it as above, and write the marker file to the data PVC.
3. `helm upgrade` to this tree's chart and image. Check that the Deployment runs the new image,
   smoke again (the database now carries this tree's migrations), and check the PVC and marker.
4. `helm rollback` to the published release. Check that the published image is back, smoke
   again and repeat the PVC check. This step runs only while the schema stamps are unchanged
   since that release. When this tree adds a migration, the published image cannot run on the
   newer schema: the job skips the rollback and logs a warning that going back needs the
   database restore in the [upgrade guide](../../../docs/ops/upgrade-guide.md).
5. The same leak check as above.

When a step fails, the job uploads a `helm-kind-diagnostics` artifact (kept 7 days): recent pod
logs, events, pod and PVC descriptions, and Helm history. Secrets are listed by name only, and any
collected file that contains a generated value is dropped.

The same workflow gates every chart release: `publish-chart.yml` calls it on the release tag. It
installs the chart packaged at the release version, upgrades to it from the newest older release,
and pushes nothing unless every step passes. See the [release process](../../../docs/release-process.md), "The chart is installed into
a cluster before it is pushed".

Not covered yet: installing with production values, ingress/TLS, OIDC, and multi-node clusters.

To run the same steps against a local Kind cluster you created yourself:

```bash
docker build -f deploy/docker/Dockerfile -t novafabric-ci:kind .
kind create cluster --name nova-helm-ci
kind load docker-image novafabric-ci:kind --name nova-helm-ci
bash scripts/helm_kind_smoke.sh run          # needs kubectl, helm 3, curl, jq
NAMESPACE=nova-ci-upgrade STATE_DIR=/tmp/helm-kind-smoke-upgrade \
  bash scripts/helm_kind_smoke.sh upgrade-from-published 0.110.0   # the published release to start from
kind delete cluster --name nova-helm-ci
```

## Security defaults

- Runs as non-root (uid/gid/fsGroup 1000), `allowPrivilegeEscalation: false`,
  all capabilities dropped, seccomp `RuntimeDefault` at pod level.
- No Kubernetes API token is mounted (`serviceAccount.automount: false`, also on the bundled
  Postgres pod); set it `true` only if you add something that needs the API.
- **Experimental:** the bundled Postgres pod runs as the image's own `postgres` user (uid/gid 70
  in the alpine image, `fsGroup: 70` with `fsGroupChangePolicy: OnRootMismatch`), with
  `runAsNonRoot`, `allowPrivilegeEscalation: false`, all capabilities dropped and seccomp
  `RuntimeDefault`. The image's entrypoint supports a non-root user that owns the data directory.
  Checked under Docker with the same user, dropped capabilities and `no-new-privileges`, on a
  fresh volume and on a volume first initialised by the root entrypoint (the previous chart);
  not yet exercised in a Kubernetes cluster (the Kind job uses an external Postgres). On a
  platform that assigns its own UIDs, set `postgres.podSecurityContext` and
  `postgres.securityContext` to `null`.
- The bundled Postgres image is pinned by digest (`postgres.image`).
- No host networking, no privileged access, no node-level capabilities.
- Schema migration runs in an init container, under `set -e`. In server mode it runs
  both Alembic tracks against the one database: first
  `nova db upgrade --backend postgres --revision head` (the MetadataStore track),
  then `nova db upgrade --track registry --backend postgres --revision head`
  (`dbRevision` overrides this revision): the registry track is the one
  `nova server start` checks, and the server refuses to start when it is stamped
  behind head. Each track keeps its own version table (`alembic_version_metadata`
  and `alembic_version`), so neither overwrites the other's stamp (new in v0.110.0).
  Earlier charts shared one `alembic_version` table, so the MetadataStore stamp
  (`v005`) made the server refuse to start with `SchemaSkewError`, and a later chart
  ran only the registry track. Dashboard mode runs `nova db upgrade --backend postgres`.
- **`dbRevision` in server mode** is a registry-track revision (`p0001`…). A pinned
  MetadataStore id such as `v001` makes the init container fail. The MetadataStore
  track always goes to its head.
- Upgrading a database an earlier chart stamped `v005` repairs it: the MetadataStore
  step moves the stamp to `alembic_version_metadata` once, then the registry step
  creates the registry tables. The move refuses (and the init container fails) when
  the two version tables disagree. Upgrading a database the server bootstrapped
  itself (the registry-only chart) rebuilds `runs` as a partitioned table, which
  needs a superuser or `BYPASSRLS` database role once. Both are described in
  [upgrade guide §4b](../../../docs/ops/upgrade-guide.md#4b-the-metadatastore-version-table-and-the-one-time-stamp-move)
  and [§4c](../../../docs/ops/upgrade-guide.md#4c-metadatastore-tables-in-server-mode),
  with the reverse stamp move for a rollback.
- Readiness/liveness probes use `/readyz` and `/livez` (HTTP GET).
- The stock `values.yaml` keeps a writable root filesystem and a bundled single-replica
  Postgres whose password you must supply: an **evaluation** default. Use
  [`values-production.yaml`](#production-values) for anything else.

## Versioning

`Chart.yaml` `version` and `appVersion` both equal the package version in
`pyproject.toml`, so `helm install` from a checkout deploys the image of that
release. `tests/docs/test_release_metadata_is_consistent.py` fails when they
drift, and `publish-chart.yml` refuses to publish a tag that disagrees with them.
