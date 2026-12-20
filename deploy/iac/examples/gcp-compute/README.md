# Example: NovaFabric on one Google Compute Engine VM

**Status: experimental.** CI runs `tofu init -backend=false` and
`tofu validate` on this example with no credentials. This project has never
applied it, and it is not deployed by any workflow. It is a first slice of the
Compute Engine example tracked in #241. **Cost warning:** `tofu apply` creates billed Google Cloud
resources (a VM, a persistent disk, and an external IPv4 address if you enable
one) in a project you control. Check current pricing for your region before
applying, and destroy what you do not use.

A thin wrapper around the provider-neutral module
[`../../modules/novafabric-single-host`](../../modules/novafabric-single-host);
read [`../../README.md`](../../README.md) for what it renders and why.

## What it creates

| Resource | Default |
|---|---|
| `google_compute_firewall` | **none**; one INGRESS rule per IP family for the CIDRs you name in `admin_cidrs` (tcp/22) or `client_cidrs` (tcp/443), targeted at the VM's network tag |
| `google_compute_instance` | Ubuntu 24.04 LTS (`boot_image`, the public image family by default; pin an exact image for reproducible rebuilds), in an **existing** network/subnetwork, **no external IP**, **no service account**, Shielded VM (secure boot, vTPM, integrity monitoring), OS Login on, project-wide SSH keys blocked, serial port off, `pd-balanced` boot disk of `os_disk_gib` (20) for the OS only; `user-data` metadata from the neutral module, read on first boot and ignored after creation |
| `google_compute_disk` (attached as `novafabric-data`) | The **data disk**: `pd-balanced` of `disk_gib` (50), mounted at `/var/lib/novafabric` (capsules, SQLite registry, server token) through `/dev/disk/by-id/google-novafabric-data`. Protected by `prevent_destroy` while `keep_disk_on_destroy = true` (the default) |

Size tiers map to `e2-medium` (small), `e2-standard-4` (medium) and
`e2-standard-8` (large); `machine_type` overrides them.

This example needs **OpenTofu 1.12 or later** (`prevent_destroy` is set from a
variable).

It creates no network, Cloud SQL instance, secret, DNS record, certificate,
service account or load balancer. Egress uses your network's own rules.

**Your network's existing firewall rules still apply.** The rules this example
creates only add access; they do not remove any. The auto-created `default`
network allows SSH (tcp/22) from `0.0.0.0/0` through its
`default-allow-ssh` rule, so use a dedicated network, or remove that rule if
the VM has an external IP.

## IAM for the person who applies

The VM itself gets no identity. The account that runs `tofu plan` and `tofu apply` needs these
predefined roles, not a basic role on the whole project. They follow Google's
[Compute Engine role reference](https://cloud.google.com/iam/docs/roles-permissions/compute)
(retrieved 2026-12-19); this project has not applied the example with them.

| Role | Needed for |
|---|---|
| `roles/compute.instanceAdmin.v1` | the VM, the data disk, the boot image and using your subnetwork. It is broader than this example needs (every instance and disk in the project), so use a project kept for this |
| `roles/compute.securityAdmin` | the firewall rules; needed only when `admin_cidrs` or `client_cidrs` is set |
| `roles/iam.serviceAccountUser` on that one account | only when `service_account_email` is set |

Enabling the Compute Engine API and creating the project, network and state backend are
separate, one-time tasks that these roles do not cover. To reach the VM over SSH through
Identity-Aware Proxy, see the
[Compose bundle steps](../../../../docs/ops/infrastructure-as-code.md#compose-release-bundle-on-the-compute-engine-vm-experimental-not-tested).

## Use

```bash
cd deploy/iac/examples/gcp-compute
cp terraform.tfvars.example terraform.tfvars   # git-ignored; placeholders only
tofu init
tofu plan     # reads your project with YOUR credentials; creates nothing
tofu apply    # creates billed resources
```

Choose a state backend for yourself (none is configured here) and protect it:
the state holds the rendered `user-data` (no secret values) and resource IDs.

Without an external IP the VM needs a route to the Ubuntu archive and the
Python package index (for example Cloud NAT, or a mirror set in
`package_index_url`) for the first boot to install NovaFabric.

With `backend = "postgres"`, write the DSN from the secret you named in
`postgres_dsn_secret_ref` into `/etc/novafabric/server.env` on the VM and start
the service, as the
[operator guide](../../../../docs/ops/infrastructure-as-code.md) describes.

## Run the pinned Compose bundle (not tested)

To run the digest-pinned Compose release bundle on this VM instead of the
host-installed server, follow the manual
[Compose bundle steps](../../../../docs/ops/infrastructure-as-code.md#compose-release-bundle-on-the-compute-engine-vm-experimental-not-tested).
A run on a real project needs the
[real-provider test gate](../../../../docs/ops/infrastructure-as-code.md#real-provider-test-gate)
first.

## Change the configuration

The capsules live on the data disk, never on the boot disk, and a
configuration change never replaces the VM: `user-data` is read on first boot
only and ignored after creation (`ignore_changes`). A new
`novafabric_version`, `public_hostname` or OIDC setting is applied **on the
host**, as the [operator guide](../../../../docs/ops/infrastructure-as-code.md#change-the-configuration-or-upgrade)
describes. A change that does replace the VM (a new `boot_image` or
`machine_type` where the provider cannot change it in place, or
`tofu apply -replace=google_compute_instance.server` to rebuild the host from
the current `user-data`) deletes only the VM and its boot disk; the data disk
is attached to the new VM, whose first boot mounts it without formatting it.
Back up first anyway.

## Teardown

While `keep_disk_on_destroy = true` (the default), **`tofu destroy` is
refused**: the data disk carries `prevent_destroy`, so the plan fails and
nothing is deleted. Capsules are evidence: a disk left behind can still be
deleted later, while a deleted one cannot be brought back.

Note the `data_disk` output first (`tofu output data_disk`). Then either:

- **Tear down and keep the evidence:** `tofu state rm google_compute_disk.data`,
  then `tofu destroy`. The VM and the firewall rules are deleted; the disk
  stays in your project, outside OpenTofu state, and **keeps billing** until
  you delete it.
- **Delete the disk too, deliberately:** take and verify a backup first
  ([backup and restore](../../../../docs/ops/backup-restore.md)), then run
  `tofu destroy -var keep_disk_on_destroy=false` (or set it in your
  `terraform.tfvars`). A disk you kept earlier is deleted with your own Google
  Cloud tooling, for example
  `gcloud compute disks delete <name>-data --zone <zone>`.
