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
| Existing object-storage endpoint for capsules | **future design**: waits on the server storage boundary (#236, #237) |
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
  to what the host must read.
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
change on the host. Back up first ([Backup and restore](backup-restore.md)):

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

## Limits of this slice

- No container-image install method yet; the host installs the PyPI release.
- No secret-store fetch on the host: you write the env file.
- No object-storage input, managed database, DNS, certificate or load balancer.
- No Azure example: Azure (#240) is future design.
- The data-volume mount (wait, format-if-empty, fstab) has not run on a real
  VM, like the rest of the cloud-init. The AWS example needs a Nitro-based
  instance type to find the volume by its NVMe ID.
- Size tiers (`small` 2 vCPU / 4 GiB, `medium` 4 / 16, `large` 8 / 32) are
  unbenchmarked starting points; see the [sizing guide](sizing-guide.md).
