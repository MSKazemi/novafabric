# Example: NovaFabric on one AWS EC2 instance

**Status: experimental.** CI runs `tofu init -backend=false` and
`tofu validate` on this example with no credentials. This project has never
applied it, and it is not deployed by any workflow. It is a first slice of the
AWS EC2 example tracked in #239. **Cost warning:** `tofu apply` creates billed AWS resources (an EC2
instance, an EBS volume, and a public IPv4 address if you enable one) in an
account you control. Nothing here is free-tier by design; check current
pricing for your region before applying, and destroy what you do not use.

A thin wrapper around the provider-neutral module
[`../../modules/novafabric-single-host`](../../modules/novafabric-single-host);
read [`../../README.md`](../../README.md) for what it renders and why. Access,
the Compose release bundle, TLS, audit checks and a cost estimate are in
[`docs/ops/aws-ec2.md`](../../../../docs/ops/aws-ec2.md) (not verified on AWS).

## What it creates

| Resource | Default |
|---|---|
| `aws_security_group` | **no ingress rule**; one rule per CIDR you name in `admin_cidrs` (tcp/22) or `client_cidrs` (tcp/443). Egress: tcp/80 and tcp/443 for OS and Python packages (`egress_cidrs`), plus tcp/5432 to `postgres_cidrs` with `backend = "postgres"` |
| `aws_iam_role` + policy + `aws_iam_instance_profile` | **not created** unless `enable_session_manager = true`; then only the five Session Manager actions |
| `aws_instance` | Ubuntu 24.04 AMI you pin (`ami_id`), in an **existing** VPC/subnet, **no public IP**, **no instance profile**, IMDSv2 required (hop limit 1), encrypted gp3 root volume of `os_disk_gib` (20) for the OS only; `user_data` from the neutral module, read on first boot and ignored after creation |
| `aws_ebs_volume` + `aws_volume_attachment` | The **data volume**: encrypted gp3 of `disk_gib` (50), in the subnet's zone, mounted at `/var/lib/novafabric` (capsules, SQLite registry, server token). Protected by `prevent_destroy` while `keep_disk_on_destroy = true` (the default). The instance is stopped before the volume is detached |

Size tiers map to `t3.medium` (small), `m7i.xlarge` (medium) and `m7i.2xlarge`
(large); `instance_type` overrides them. Use a **Nitro-based** type: the host
finds the data volume by its NVMe ID
(`/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol…`); on a Xen type the
volume never appears and the service does not start.

This example needs **OpenTofu 1.12 or later** (`prevent_destroy` is set from a
variable).

It creates no VPC, subnet, database, secret, DNS record, certificate or load
balancer, and no IAM role unless you enable Session Manager. Bring those
yourself, or leave them out.

## Use

```bash
cd deploy/iac/examples/aws-ec2
cp terraform.tfvars.example terraform.tfvars   # git-ignored; placeholders only
tofu init
tofu plan     # reads your account with YOUR credentials; creates nothing
tofu apply    # creates billed resources
```

Choose a state backend for yourself (none is configured here) and protect it:
the state holds the rendered `user_data` (no secret values) and resource IDs.

Without a public IP the instance needs a route to the Ubuntu archive and the
Python package index (for example a NAT gateway, or a mirror set in
`package_index_url`) for the first boot to install NovaFabric.

With `backend = "postgres"`, write the DSN from the secret you named in
`postgres_dsn_secret_ref` into `/etc/novafabric/server.env` on the instance
and start the service, as the
[operator guide](../../../../docs/ops/infrastructure-as-code.md) describes. With
no instance profile the instance cannot read AWS Secrets Manager itself; that
is the default on purpose.

## Change the configuration

The capsules live on the data volume, never on the root volume, and a
configuration change never replaces the instance: `user_data` is read on first
boot only and ignored after creation (`ignore_changes`). A new
`novafabric_version`, `public_hostname` or OIDC setting is applied **on the
host**, as the [operator guide](../../../../docs/ops/infrastructure-as-code.md#change-the-configuration-or-upgrade)
describes. A change that does replace the instance (a new `ami_id` or
`instance_type`, or `tofu apply -replace=aws_instance.server` to rebuild the
host from the current `user_data`) stops the old instance, detaches the data
volume, and attaches it to the new one, whose first boot mounts it without
formatting it. Back up first anyway.

## Teardown

While `keep_disk_on_destroy = true` (the default), **`tofu destroy` is
refused**: the data volume carries `prevent_destroy`, so the plan fails and
nothing is deleted. Capsules are evidence: a volume left behind can still be
deleted later, while a deleted one cannot be brought back.

Note the `data_volume_id` output first (`tofu output data_volume_id`). Then
either:

- **Tear down and keep the evidence:** `tofu state rm aws_ebs_volume.data`,
  then `tofu destroy`. The instance, the attachment and the security group are
  deleted; the volume stays in your account, outside OpenTofu state, and
  **keeps billing** until you delete it.
- **Delete the volume too, deliberately:** take and verify a backup first
  ([backup and restore](../../../../docs/ops/backup-restore.md)), then run
  `tofu destroy -var keep_disk_on_destroy=false` (or set it in your
  `terraform.tfvars`). A volume you kept earlier is deleted with your own AWS
  tooling, for example `aws ec2 delete-volume --volume-id <data_volume_id>`.
