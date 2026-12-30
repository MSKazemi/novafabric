# Infrastructure as code: one NovaFabric server host (OpenTofu)

`deploy/iac/` holds OpenTofu templates that render everything a single Linux
host needs to run the NovaFabric server (`nova server start`), plus two thin
provider examples. This page is the operator view; the template reference is
[deploy/iac/README.md](../../deploy/iac/README.md).

**OpenTofu is the supported tool** (MPL-2.0). Every command on this page is a
`tofu` command, and CI runs only OpenTofu. The provider examples need OpenTofu
1.12 or later: they set `prevent_destroy` from a variable, which is
OpenTofu-only. The provider-neutral module's HCL is also compatible with
Terraform, which this project does not test or document further.

| Piece | Status |
|---|---|
| Provider-neutral module `deploy/iac/modules/novafabric-single-host` | **experimental**: format, validation and plan-only contract tests run offline in CI on every change to `deploy/iac/`; it has never been applied by this project, and its cloud-init has not been boot-tested on a real VM |
| AWS EC2 example `deploy/iac/examples/aws-ec2` | **experimental**, a first slice of #239: `init -backend=false`, `validate` and tests against a mock provider in CI only; never applied, and not deployed by any workflow |
| GCP Compute Engine example `deploy/iac/examples/gcp-compute` | **experimental**, a first slice of #241: `init -backend=false`, `validate` and tests against a mock provider in CI only; never applied, and not deployed by any workflow |
| Azure | **future design** (#240): no module, example or workflow |
| Existing object-storage endpoint for capsules | **future design** as module wiring: the input only writes a commented placeholder. The server's own [S3 capsule store](server-deployment.md#s3-capsule-store-experimental) is **experimental** and you configure it by hand |
| Kubernetes | use the [Helm chart](../../deploy/helm/novafabric/README.md) instead (see [Server Deployment](server-deployment.md)) |

The server itself is **experimental and single-tenant** whatever installs it.
Nothing here is high availability, a managed service or a production
certification.

## What a host gets

The module's `user_data` output is a `#cloud-config` document for Ubuntu 24.04
LTS (Python 3.12, the minimum NovaFabric supports). cloud-init reads it on the
**first boot only**. On that boot it:

1. creates the `novafabric` system user (no login shell);
2. with a dedicated data volume (`data_device`, which both examples set),
   mounts it at `/var/lib/novafabric` through `/etc/fstab` (`nofail`), by its
   stable `/dev/disk/by-id/` path, after waiting up to 5 minutes for it to be
   attached. It formats the volume (ext4) **only if it carries no signature at
   all**, so a volume that already holds capsules is mounted as it is. The
   service then runs only while that volume is mounted
   (`RequiresMountsFor`, `ConditionPathIsMountPoint`), never on the boot disk;
3. installs one exact release, `novafabric[server]==X.Y.Z`, into
   `/opt/novafabric/venv`, from the default index or your `package_index_url`
   mirror, with pip's update check turned off;
4. writes `/etc/novafabric/server.yaml` (backend, `host: 127.0.0.1`, port, and
   the `oidc:` block when you set an issuer and audience; never a secret);
5. writes and enables `novafabric.service`. Before every start it migrates
   both schema tracks, the MetadataStore track first and then the registry
   track that the server's schema-skew guard checks (the same order as the
   container image). It then runs `nova server start --host 127.0.0.1` as
   `novafabric`, with `/var/lib/novafabric` as its only writable path;
6. writes `/etc/novafabric/server.env.example` and Caddy/nginx examples in
   `/etc/novafabric/reverse-proxy/`. **TLS is yours:** no proxy is installed,
   no certificate is requested, and the API port is never opened.

## Secure defaults

- **Nothing is reachable from outside** until you set `admin_cidrs` (SSH) or
  `client_cidrs` (HTTPS to your reverse proxy). A range with prefix length 0
  (`/0`, also written `/00`) is refused for SSH, and for HTTPS unless you set
  `allow_public_https = true`.
- **Secrets by name, never by value.** `postgres_dsn_secret_ref` takes the
  name of a secret in your store; a pasted DSN is rejected at plan time (a
  `postgresql://…` URI, a libpq `host=… password=…` keyword string, or any
  value containing whitespace), and `backend = "postgres"` without it is refused. There is no
  default database password: nothing here creates a database or a database
  user. You write the DSN on the host, so it stays out of user-data, plans and
  OpenTofu state.
- **Optional existing object-storage endpoint (experimental).**
  `object_storage_endpoint_url` (default `null`) records the https URL of an
  S3-compatible service you run. It appears only as a commented placeholder in
  `server.env.example`, under a name the server does not read; the module
  provisions no bucket and accepts no credentials. The server does have an
  opt-in [S3 capsule store](server-deployment.md#s3-capsule-store-experimental) (**experimental**, one
  organization only; filesystem is the default). To try it on a host, add
  `novafabric[worm-s3]` to the virtualenv (the module installs only
  `novafabric[server]`, which has no `boto3`), give the service AWS
  credentials, and set `NOVAFABRIC_SERVER_CAPSULE_STORE_BACKEND=s3`,
  `NOVAFABRIC_SERVER_CAPSULE_STORE_BUCKET` and, for a service other than AWS,
  `NOVAFABRIC_SERVER_CAPSULE_STORE_ENDPOINT_URL` in the env file. This project
  has not tested these steps with the module.
- **Evidence is on its own disk.** In both examples the capsules, the
  registry and the server token live on a dedicated data volume, not on the
  boot disk, so replacing the instance never takes them with it.
  `keep_disk_on_destroy` defaults to `true`, which sets `prevent_destroy` on
  that volume: any plan that would delete it is refused, `tofu destroy`
  included (see [Teardown](#teardown)).
- **Your network's existing firewall rules still apply.** The examples only
  add rules; they never remove one. On GCP, the auto-created `default` network
  allows SSH from `0.0.0.0/0` (its `default-allow-ssh` rule), so use a
  dedicated network, or remove that rule if the VM has an external IP. On AWS,
  the instance gets only the security group this example creates.
- **No cloud identity by default.** The AWS example attaches no instance
  profile and the GCP example no service account. Grant one yourself, scoped
  to what the host must read. The AWS example can create one that allows only
  Session Manager (`enable_session_manager`, off by default).
- **AWS operators:** [NovaFabric on one AWS EC2 instance](aws-ec2.md) covers
  access, the Compose bundle, TLS, audit checks and cost (experimental, not
  verified on AWS).
- **No public IP by default** in either example.

## Validate offline

Requires only the `tofu` binary (CI pins OpenTofu 1.13.11). No account,
credential or cloud CLI:

```bash
tofu fmt -check -recursive deploy/iac
for d in deploy/iac/modules/novafabric-single-host deploy/iac/examples/aws-ec2 deploy/iac/examples/gcp-compute; do
  tofu -chdir="$d" init -backend=false && tofu -chdir="$d" validate && tofu -chdir="$d" test
done
```

In the module, `tofu test` runs the plan-only contract tests in
`modules/novafabric-single-host/tests/`: closed defaults, a loopback-only
listener, the pinned installer, both migration tracks, the data-volume mount,
and the refusals (an SSH `/0` or `/00`, a public HTTPS range without the
opt-in, a DSN pasted as a secret name in URI or keyword form, `workers > 1` on
SQLite, a moving version such as `latest`, a plain-http index, OIDC with only
one of its two keys, a kernel device name such as `/dev/sdb`). In each
example, `tofu test` replaces the provider with a **mock provider** (the real
one is never started, no credential is read, no cloud API is called) and
checks that a new hostname, OIDC setting or version keeps the instance and
the data volume. Mocks do not model a provider's own replacement decisions, so
those tests check the inputs to them (user-data ignored after creation, the
data volume independent of it). The `iac-validate` workflow runs the same
commands.

## Deploy with a provider example

**Cost warning:** applying an example creates billed resources in your account
or project. Read the example's README first:
[AWS](../../deploy/iac/examples/aws-ec2/README.md) ·
[GCP](../../deploy/iac/examples/gcp-compute/README.md).

1. Copy `terraform.tfvars.example` to `terraform.tfvars` (git-ignored) and fill
   in placeholders: region, existing network, image and `novafabric_version`.
2. Configure a state backend you trust; the examples ship none.
3. `tofu init`, `tofu plan` (reads your account with your credentials), then
   `tofu apply`.

### After first boot

On the host (SSH or your provider's session access):

```bash
sudo systemctl status novafabric
curl -fsS http://127.0.0.1:7433/livez
curl -fsS http://127.0.0.1:7433/readyz
sudo cat /var/lib/novafabric/home/.server-token   # SQLite without OIDC: the local bearer token
```

With `backend = "postgres"` the unit is **skipped** until the env file exists.
Write the DSN from your secret store and start it:

```bash
sudo install -m 0600 -o root -g root /dev/null /etc/novafabric/server.env
sudoedit /etc/novafabric/server.env   # NOVAFABRIC_POSTGRES_DSN=… and NOVAFABRIC_METADATA_DSN=…
sudo systemctl start novafabric
```

Then install a reverse proxy, adapt one of the examples in
`/etc/novafabric/reverse-proxy/` and provision its certificate. Server
configuration, authentication and roles are covered in
[Server Deployment](server-deployment.md) and the
[Server admin guide](server-admin-guide.md).

### Change the configuration or upgrade

cloud-init runs once, and both examples ignore user-data after creation, so
changing `novafabric_version`, `public_hostname` or the OIDC inputs and
running `tofu apply` changes **nothing** on a running host and never replaces
it. Keep those inputs in step with the host for the record, and apply the
change on the host. Back up first ([Backup and restore](backup-restore.md)).

**Manual backup on this host (experimental, not run on a provisioned host).** A shell
does not get the service's environment, and the capsules are beside the home, in
`/var/lib/novafabric/capsules`. Name both, or the set has no capsules:

```bash
sudo install -d --owner=novafabric --group=novafabric --mode=0700 /var/lib/novafabric/backups
sudo --user=novafabric env HOME=/var/lib/novafabric \
  NOVAFABRIC_HOME=/var/lib/novafabric/home \
  NOVAFABRIC_CAPSULE_DIR=/var/lib/novafabric/capsules \
  /opt/novafabric/venv/bin/nova backup create -o /var/lib/novafabric/backups/
```

With the `postgres` backend also pass `--profile pg` and the DSN
([Backup and restore](backup-restore.md)). Copy the set off the host. Then:

- **Upgrade:** run
  `sudo /opt/novafabric/venv/bin/python -m pip install 'novafabric[server]==X.Y.Z'`,
  then `sudo systemctl restart novafabric`. The unit migrates both schema
  tracks before it starts. Read the [upgrade guide](upgrade-guide.md) first.
- **OIDC:** edit the `oidc:` block of `/etc/novafabric/server.yaml`, then
  restart the service.
- **Hostname:** edit your reverse proxy's configuration (the examples in
  `/etc/novafabric/reverse-proxy/` show the shape).

To rebuild the host from the current user-data instead, replace the instance
on purpose (`tofu apply -replace=aws_instance.server` or
`-replace=google_compute_instance.server`). The data volume is detached,
attached to the new instance, and mounted without being formatted; everything
on the boot disk (the virtualenv, `/etc/novafabric/server.env`, your proxy
configuration) is rebuilt or must be written again.

## Teardown

While `keep_disk_on_destroy = true` (the default), **`tofu destroy` is
refused**: the data volume carries `prevent_destroy`, so the plan fails and
nothing is deleted. Capsules are evidence: a disk left behind can be deleted
later, while a deleted one cannot be brought back. An existing PostgreSQL
service is never touched. Note the disk output first (`data_volume_id` on AWS,
`data_disk` on GCP), then either:

- **tear down and keep the evidence:** remove the data volume from state
  (`tofu state rm aws_ebs_volume.data` or
  `tofu state rm google_compute_disk.data`), then `tofu destroy`. The volume
  stays in your account, outside OpenTofu state, and **keeps billing** until
  you delete it with your provider's own tooling; or
- **delete it too, deliberately:** take and verify a backup first
  ([Backup and restore](backup-restore.md)), then
  `tofu destroy -var keep_disk_on_destroy=false`.

Each example's README has the exact steps.

## Compose release bundle on the Compute Engine VM (experimental, not tested)

The [Compose release bundle](../installation.md#compose-release-bundle-experimental)
(PostgreSQL and the experimental dashboard, every image pinned by digest) can
run on the VM the GCP example creates, in place of the host-installed server.
These are manual steps. This project has not run them on any VM, and no
template or workflow automates them. Complete the
[real-provider test gate](#real-provider-test-gate) first.

### Before applying

- In `terraform.tfvars`, set `admin_cidrs = ["35.235.240.0/20"]` (SSH through
  Identity-Aware Proxy), keep `assign_public_ip = false` and leave
  `client_cidrs` empty: you reach the dashboard through an SSH tunnel.
- Grant the operator, not the VM, `roles/iap.tunnelResourceAccessor` and
  `roles/compute.osAdminLogin`. The VM keeps no service account.
- Give the subnetwork outbound access (for example Cloud NAT) to the Ubuntu
  archive, the Python package index and the registries `ghcr.io` and Docker Hub.

### 1. Verify the bundle on your workstation, then copy it

The bundle is attached to a GitHub Release after that release is verified, so the newest version
may not have it yet. If the download finds no asset, use the newest release that lists
`novafabric-compose-<version>.tar.gz`, and the same version in every command below.

```bash
V=0.128.0
gh release download "v$V" --repo MSKazemi/novafabric \
  --pattern "novafabric-compose-$V.tar.gz" --pattern "novafabric-compose-$V.tar.gz.sigstore.json"
cosign verify-blob "novafabric-compose-$V.tar.gz" \
  --bundle "novafabric-compose-$V.tar.gz.sigstore.json" \
  --certificate-identity https://github.com/MSKazemi/novafabric/.github/workflows/verify-release.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
tar -xOzf "novafabric-compose-$V.tar.gz" "novafabric-compose-$V/bundle.json" | grep "\"version\": \"$V\""
sha256sum "novafabric-compose-$V.tar.gz" > "novafabric-compose-$V.sha256"
gcloud compute scp --tunnel-through-iap --zone <zone> \
  "novafabric-compose-$V.tar.gz" "novafabric-compose-$V.sha256" novafabric:
```

Stop if any command fails.

### 2. Put Docker's state on the data disk

On the VM (`gcloud compute ssh --zone <zone> --tunnel-through-iap novafabric`),
check the copy, wait for the first boot to finish, and stop the host-installed
server:

```bash
V=0.128.0
sha256sum -c "novafabric-compose-$V.sha256"
sudo cloud-init status --wait
mountpoint /var/lib/novafabric          # stop here if it is not a mount point
sudo systemctl disable --now novafabric
```

Configure Docker **before** installing it, so the PostgreSQL volume (`pg-data`)
is created on the data disk and not on the boot disk, which is deleted with the
VM. The drop-in keeps Docker from starting when the disk is not mounted.

```bash
sudo install -d /etc/docker /etc/systemd/system/docker.service.d
echo '{"data-root": "/var/lib/novafabric/docker"}' | sudo tee /etc/docker/daemon.json
printf '[Unit]\nRequiresMountsFor=/var/lib/novafabric\n' |
  sudo tee /etc/systemd/system/docker.service.d/data-disk.conf
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2
sudo docker info --format '{{.DockerRootDir}}'   # must print /var/lib/novafabric/docker
```

### 3. Install the bundle

```bash
sudo install -d -m 0700 /var/lib/novafabric/compose
sudo tar -xzf "novafabric-compose-$V.tar.gz" -C /var/lib/novafabric/compose
sudo -i
cd /var/lib/novafabric/compose/novafabric-compose-0.128.0
export NOVA_DATA_DIR=/var/lib/novafabric/compose/data
sha256sum -c SHA256SUMS
```

Then follow "Install" in the bundle's own `README.md`, which matches the
version you downloaded. After it creates `.env`, record the data directory
there so later `docker compose` commands use it:

```bash
printf 'NOVA_DATA_DIR=%s\n' "$NOVA_DATA_DIR" >> .env
```

Reach the dashboard from your workstation through a tunnel, and get its token
as the bundle README describes:

```bash
gcloud compute ssh --zone <zone> --tunnel-through-iap novafabric -- -L 4321:localhost:4321
```

The dashboard listens on `127.0.0.1:4321`. To serve other users, terminate TLS
in a reverse proxy on the VM (the examples in
`/etc/novafabric/reverse-proxy/` point at port 7433; change it to 4321) and
only then name `client_cidrs`. The examples pass the public `Host` header on,
and the dashboard answers only loopback names until you
[list that host](../cli-reference.md#allowed-hosts) (**experimental**): put
`NOVAFABRIC_SERVE_ALLOWED_HOSTS=<public name>` in the bundle's `.env` and
recreate the service.

That dashboard runs in a container and binds `0.0.0.0` inside it, so its
[comparison limits](../api-reference.md#long-runs-paging-and-the-comparison-limits) are on
whatever the proxy sends. For a `nova serve` run on loopback without a container:
if the proxy runs on the same host, does not add a forwarding header and no host is listed, set the [diff caps](../api-reference.md#long-runs-paging-and-the-comparison-limits) explicitly (`--max-diff-calls` / `--max-diff-bytes`, or `NOVA_SERVE_MAX_DIFF_CALLS` / `NOVA_SERVE_MAX_DIFF_BYTES`), because the server then treats requests as local.

**Replacing the VM** with this stack on the data disk is not covered. The new
VM's first boot starts the host-installed server again, and systemd changes the
ownership of everything under `/var/lib/novafabric` if the directory's owner
differs from the new `novafabric` user, which would break the PostgreSQL volume.
Before any replacement, take the dump and the data directory copy from
"Upgrade" in the bundle README and keep them off the VM.

## Real-provider test gate

Offline `validate` and mock-provider tests are the only checks this project
runs. A run against a real cloud account needs the repository owner's separate,
written approval **before** any `tofu plan` or `tofu apply`, or creating a cluster
or installing the chart on one, naming the project,
region, spending limit and the date by which everything is deleted. Merging a
change here is not that approval. Record with the run:

- the commit, the OpenTofu version and the bundle checksum;
- the health checks, and for the Compose bundle `docker compose ps` and the
  `DockerRootDir` line;
- the teardown output below.

Cleanup for the GCP example, after `sudo docker compose down` on the VM if the
bundle ran (never `down -v` while the data matters). The disk is protected, so
choose one path from [Teardown](#teardown); for a throwaway test with no
evidence to keep:

```bash
tofu destroy -var keep_disk_on_destroy=false
gcloud compute instances list --project <project> --filter="name=novafabric"
gcloud compute disks list --project <project> --filter="name~^novafabric"
gcloud compute firewall-rules list --project <project> --filter="name~^novafabric-allow-"
```

All three lists must be empty. Also remove what you created for the test outside
the example (Cloud NAT, network, IAM grants). Until such a record exists, the
labels on this page stay as they are.

## Limits of this slice

- No automated container install: the templates install the PyPI release. The
  [Compose bundle steps for GCP](#compose-release-bundle-on-the-compute-engine-vm-experimental-not-tested)
  are manual, and so is running the [AWS bootstrap script](aws-ec2.md#compose-release-bundle-on-the-instance).
- No secret-store fetch on the host: you write the env file.
- No object-storage wiring, managed database, DNS, certificate or load balancer;
  see [staged cloud extensions](#staged-cloud-extensions-not-tested) for what
  exists and what is verified.
- No Azure example: Azure (#240) is future design.
- The data-volume mount (wait, format-if-empty, fstab) has not run on a real
  VM, like the rest of the cloud-init. The AWS example needs a Nitro-based
  instance type to find the volume by its NVMe ID.
- Size tiers (`small` 2 vCPU / 4 GiB, `medium` 4 / 16, `large` 8 / 32) are
  unbenchmarked starting points; see the [sizing guide](sizing-guide.md).

## Staged cloud extensions (not tested)

These are the managed services an AWS or Google Cloud operator might add around
the single-host examples. This section keeps code that exists in this
repository apart from a deployment that is verified: **none of these extensions
has run against a live cloud service in this project's CI**, and neither
example wires any of them in. The last column labels the extension as a
deployment; the library's own label, where it has one, is in the column before.

| Extension | AWS | Google Cloud | What exists in this repository | As a deployment extension |
|---|---|---|---|---|
| Managed Kubernetes | EKS | GKE | The generic [Helm chart](../../deploy/helm/novafabric/README.md). CI installs, upgrades and rolls it back on Kind (Kubernetes 1.37) only. Its hooks are generic: `serviceAccount.annotations` (where an IRSA or Workload Identity binding would go; nothing in the chart uses a cloud identity), `storageClass`, `ingress.className` and `service.type`. For GKE there is an optional [values overlay](../../deploy/helm/novafabric/README.md#google-kubernetes-engine-values-experimental-not-run-on-gke) | **experimental**: the GKE overlay is checked by rendering only and has not run on GKE; EKS has no example (epic #228) |
| Managed PostgreSQL | RDS | Cloud SQL | Server mode takes any PostgreSQL through the chart's `externalDatabase.*` values or `NOVAFABRIC_POSTGRES_DSN`. The examples take `backend = "postgres"` and `postgres_dsn_secret_ref`, but the host does not fetch that secret: you write the env file. CI tests PostgreSQL 16 in containers only. TLS to the database (`sslmode`) is not documented, and there is no IAM database authentication. The server is **experimental** whatever database it uses | **future design**: no managed instance has been used |
| Key management | AWS KMS | Cloud KMS | NovaSeal signing backends (`AwsKmsSigningBackend`, `GcpKmsSigningBackend`; install `novafabric[seal-aws]` or `novafabric[seal-gcp]`) and key-wrapping backends for encryption at rest (`AwsKmsWrappingBackend`, `GcpKmsWrappingBackend`), both **experimental** in the [ROADMAP](../../ROADMAP.md) (the interfaces they implement have their own [stability labels](../novaseal-stability.md)). Tested with moto and in-memory fakes; no CI run reaches a live KMS ([encryption at rest](encryption-at-rest.md)) | **future design** as part of a deployment: neither example nor the chart configures a KMS key, and the examples name no key for their disks ([deployment matrix](deployment-matrix.md#data-residency-and-identity-ownership)) |
| Object storage | S3 | GCS | Write-once (WORM) adapters, **experimental** ([glossary](../glossary.md)); install `novafabric[worm-s3]` or `novafabric[worm-gcs]`. `nova backup`, `nova restore` and `nova rebuild-metadata-db` use the S3 family when `--backend` or `NOVA_OCS_BACKEND` selects it and `NOVA_S3_BUCKET` names the bucket (GCS and Azure: from Python only, no setting names their bucket or container yet); `nova storage validate` checks an S3 bucket's Object Lock (`--endpoint`, `--bucket`). Tested with mocks, and nightly against a SeaweedFS S3-compatible endpoint; never against AWS S3 or GCS in CI. Separately, `nova server` has an opt-in [S3 capsule store](server-deployment.md#s3-capsule-store-experimental) (experimental; `novafabric[worm-s3]` or `novafabric[scale]`; the filesystem is the default). It covers upload, get, list, evidence export and seal verification, for one organization and sealed capsules only; delete, score submission, replay, registration suggestions and usage reports answer `501`. It is tested with an in-process stand-in and a SeaweedFS container, never against AWS S3. There is no GCS server store, and the S3 store has not been run against GCS | **future design**: neither example nor the chart creates a bucket or configures the server to use one, and neither the `[server]` extra nor the release image includes `boto3`. The server's S3 capsule store is in the column before |

**No Cloud Run or other serverless path.** By default the server keeps capsules
on a filesystem and its registry in SQLite, which needs file locking.
Cloud Run's persistent file option is an NFS mount, and "Cloud Run does not
support NFS locking"
([Cloud Run: NFS volume mounts](https://cloud.google.com/run/docs/configuring/services/nfs-volume-mounts#limitations),
retrieved 2026-12-07). So this project makes no Cloud Run claim.

Moving any row forward takes a run against the real service with a separately
approved account and budget, recorded with its verification and teardown
output; until then the label stays.
