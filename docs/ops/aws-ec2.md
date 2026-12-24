# NovaFabric on one AWS EC2 instance

**Status: experimental, not verified on AWS.** This project has never applied
the OpenTofu example, never run the steps on this page on an EC2 instance and
never used them against an AWS account. CI checks the templates offline with a
mock provider; the bootstrap script is tested against stand-ins for Docker,
systemd and apt. Treat the page as a reviewed starting point for a pilot.

The page adds the AWS specifics around two things that already exist: the
[`aws-ec2` OpenTofu example](../../deploy/iac/examples/aws-ec2/README.md)
(security group, instance, encrypted data volume) and the
[Compose release bundle](../installation.md#compose-release-bundle-experimental)
(PostgreSQL and the experimental dashboard, images pinned by digest). The
shared behaviour, including teardown, is in
[Infrastructure as code](infrastructure-as-code.md). EKS, RDS, KMS and S3 are
not part of this path; see
[staged cloud extensions](infrastructure-as-code.md#staged-cloud-extensions-not-tested).

## Network prerequisites

The example creates **no VPC or subnet**. Bring:

- a VPC and one subnet (private is the expected default);
- outbound tcp/80 and tcp/443 from that subnet to the Ubuntu archive, the
  Python package index, `ghcr.io` and Docker Hub: a NAT gateway, a mirror or
  proxy, or a public subnet with `associate_public_ip_address = true`. NAT
  gateways and public IPv4 addresses are billed;
- outbound tcp/443 to the Systems Manager endpoints if you use Session Manager
  (through the same route, or through VPC interface endpoints, which are billed).

The security group the example creates has **no inbound rule** unless you name
`admin_cidrs` or `client_cidrs`.

## Identity and access

By default the instance has no AWS identity. Set
`enable_session_manager = true` to create an IAM role and instance profile
(**experimental**) that allow only the five actions AWS documents for a
[minimal Session Manager role](https://docs.aws.amazon.com/systems-manager/latest/userguide/getting-started-create-iam-instance-profile.html):
`ssm:UpdateInstanceInformation` and four `ssmmessages:` channel actions. It
grants no S3, KMS, Secrets Manager or CloudWatch Logs access, so session logs
are not shipped anywhere. Any process on the instance can use the role's
credentials; containers on Docker's bridge network cannot reach them, because
the example requires IMDSv2 with a hop limit of 1. AWS lists Ubuntu Server
24.04 LTS among the
[AMIs that have SSM Agent preinstalled](https://docs.aws.amazon.com/systems-manager/latest/userguide/ami-preinstalled-agent.html)
(retrieved 2026-12-19); check that the agent is running on the AMI you pin.

On your workstation you need the AWS CLI, its Session Manager plugin, and IAM
permission to start sessions on this instance. A shell, with no inbound rule
and no key:

```bash
I=$(tofu output -raw instance_id)
aws ssm start-session --target "$I"
```

## Compose release bundle on the instance

Experimental, not tested. `deploy/iac/compose-bootstrap.sh` performs the steps;
no template or workflow runs it for you. Complete the
[real-provider test record](#real-provider-test-and-teardown-record) rules first.

Before `tofu apply`, set `enable_session_manager = true` and `key_name` (an EC2
key pair, used only to copy files over Session Manager) in `terraform.tfvars`,
and leave `admin_cidrs` and `client_cidrs` empty.

Verify the bundle on your workstation, then copy it and the script from a
checkout of this repository
([SSH through Session Manager](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-getting-started-enable-ssh-connections.html)):

The bundle is attached by the daily release check, not when the release is published, so the newest
version may not have it for up to a day or so. If the download finds no asset, use the newest release that lists
`novafabric-compose-<version>.tar.gz`, and the same version in every command below.

```bash
V=0.123.0   # the release you deploy
gh release download "v$V" --repo MSKazemi/novafabric \
  --pattern "novafabric-compose-$V.tar.gz" --pattern "novafabric-compose-$V.tar.gz.sigstore.json"
cosign verify-blob "novafabric-compose-$V.tar.gz" \
  --bundle "novafabric-compose-$V.tar.gz.sigstore.json" \
  --certificate-identity https://github.com/MSKazemi/novafabric/.github/workflows/verify-release.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
tar -xOzf "novafabric-compose-$V.tar.gz" "novafabric-compose-$V/bundle.json" | grep "\"version\": \"$V\""
sha256sum "novafabric-compose-$V.tar.gz"   # note this digest
scp -i <key.pem> \
  -o ProxyCommand="aws ssm start-session --target %h --document-name AWS-StartSSHSession --parameters portNumber=%p" \
  "novafabric-compose-$V.tar.gz" deploy/iac/compose-bootstrap.sh "ubuntu@$I:"
```

Stop if any command fails. Then, in a session on the instance (the files are
in the `ubuntu` user's home directory, so become root first):

```bash
sudo -i
cloud-init status --wait
cd /home/ubuntu
bash compose-bootstrap.sh novafabric-compose-0.123.0.tar.gz <digest from your workstation>
```

The script stops, without changing the host, unless it runs as root, the
digest matches, `/var/lib/novafabric` is a mount point (the data volume) and
`/etc/docker/daemon.json` is absent or already its own. It then disables the
host-installed server, points Docker's `data-root` at the data volume, installs
`docker.io` and `docker-compose-v2` from the Ubuntu archive (their versions are
not pinned), unpacks the bundle, checks `SHA256SUMS`, creates `.env` (mode
0600, random PostgreSQL password, never printed), runs the bundle's preflight
and starts the stack. Running it again with the same bundle keeps `.env` and
the data. It refuses to install a second version; follow "Upgrade" and "Roll
back" in the bundle's own `README.md`.

Reach the dashboard from your workstation through a tunnel:

```bash
aws ssm start-session --target "$I" --document-name AWS-StartPortForwardingSession \
  --parameters portNumber=4321,localPortNumber=4321
```

Open `http://127.0.0.1:4321/dashboard` and paste the token, which you read on
the instance, as root (`sudo -i`) in
`/var/lib/novafabric/compose/novafabric-compose-<version>/`, with
`docker compose exec -T nova cat /data/nova/.serve-token`.

**Replacing the instance** with this stack on the data volume is not covered:
the new instance's first boot starts the host-installed server again, which can
change file ownership under `/var/lib/novafabric`. Back up first and keep the
copy off the instance.

## TLS and public exposure

- **Operator-only access needs no certificate.** Both published ports listen on
  loopback, and the Session Manager tunnel encrypts the traffic to the
  instance.
- **Serving other users needs TLS, which is yours.** Run a reverse proxy on the
  instance in front of `127.0.0.1:4321`, starting from the examples in
  `/etc/novafabric/reverse-proxy/` (change port 7433 to 4321). The dashboard
  answers only loopback names until you
  [list the public host](../cli-reference.md#allowed-hosts): set
  `NOVAFABRIC_SERVE_ALLOWED_HOSTS` in the bundle's `.env` and recreate the
  service. Only then name `client_cidrs`; this also needs a public address or a
  load balancer, neither of which the example creates.
- **Never publish 4321 or 7433.** The dashboard token carries the `admin`
  scope. A range with prefix length 0 is refused for SSH, and for HTTPS unless
  you set `allow_public_https = true`.

## Storage persistence and backup

| What | Where | Survives |
|---|---|---|
| Capsules, dashboard registry and token, `.env`, Docker volumes (PostgreSQL) | The encrypted data volume at `/var/lib/novafabric` | A stop, a reboot, instance replacement, and `tofu destroy` only if you take the volume out of state first |
| Operating system, proxy configuration, Docker settings | The root volume | Deleted with the instance |

The data volume is a single volume in a single availability zone. It is not a
backup. Before an upgrade, a replacement or a teardown, take the PostgreSQL
dump and the data directory copy described under "Upgrade" in the bundle
`README.md`, and keep them off the instance
([Backup and restore](backup-restore.md)). If you also take EBS snapshots, run
`docker compose stop` in the bundle directory first: a snapshot of a running database is only
crash-consistent. A dump, a copy or a snapshot holds the database password, the
dashboard token and capsules that can contain prompt and response text; protect
it like the host. This project has not tested a restore from a snapshot.

## Audit checks

Run these after installation and keep the output. From your workstation:

```bash
# IMDSv2 "required", no public address unless you asked, and which profile
aws ec2 describe-instances --instance-ids "$I" \
  --query "Reservations[].Instances[].[MetadataOptions.HttpTokens,PublicIpAddress,IamInstanceProfile.Arn]"
# both volumes report Encrypted = true
aws ec2 describe-volumes --filters Name=attachment.instance-id,Values="$I" \
  --query "Volumes[].[VolumeId,Encrypted,Size]"
# only the inbound rules you named (IsEgress = false)
aws ec2 describe-security-group-rules --filters Name=group-id,Values=<security group id>
```

On the instance, as root (`sudo -i`) in the bundle directory:

```bash
ss -ltnp                                        # 4321 on 127.0.0.1 only; no 0.0.0.0:5432
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4321/api/runs   # 401
docker info --format '{{.DockerRootDir}}'       # /var/lib/novafabric/docker
docker compose ps                               # both services healthy
systemctl is-enabled novafabric                 # disabled
stat -c '%a %U' .env                            # 600 root
```

To check the evidence itself, run the
[verification steps](backup-restore.md#15-verify-after-restore--restore-is-not-done-until-this-passes)
against your capsules.

## Cost estimate and budget risk

`tofu apply` creates billed resources. Assume **no free tier**: nothing here is
chosen to fit one. `scripts/aws_ec2_cost_estimate.py` (**experimental**, offline,
standard library) adds up the rates you give it. It contains no price; read the
current ones for your region from AWS. The numbers below are made up to show
the syntax:

```bash
python3 scripts/aws_ec2_cost_estimate.py \
  --instance-hourly 0.10 --gp3-gb-month 0.10 \
  --nat-hourly 0.05 --nat-gb 10 --nat-per-gb 0.05 \
  --budget 100
```

It exits 1 when the total is over `--budget`. It is not a quote and it does not
watch your account. Risks to plan for:

- stopping the instance ends instance charges only: volumes, snapshots, NAT
  gateways, interface endpoints and public addresses keep billing;
- a data volume kept at teardown bills until you delete it;
- the NAT gateway can cost more than a small instance;
- data transfer, load balancers and logs are outside the estimate.

Set a budget alert in your AWS account before applying, and delete a pilot on a
date you choose in advance.

## Real-provider test and teardown record

A run against a real account needs the repository owner's separate, written
approval first, as the
[test gate](infrastructure-as-code.md#real-provider-test-gate) says: account,
region, spending limit and deletion date. Record the commit, the OpenTofu
version, the bundle digest, the audit check output and the teardown output.

Teardown for a throwaway test with no evidence to keep (for anything else, keep
the data volume: see the example's
[Teardown](../../deploy/iac/examples/aws-ec2/README.md#teardown)):

```bash
tofu destroy -var keep_disk_on_destroy=false
aws ec2 describe-instances --filters Name=tag:Name,Values=novafabric \
  Name=instance-state-name,Values=pending,running,stopping,stopped
aws ec2 describe-volumes --filters Name=tag:Name,Values=novafabric,novafabric-data
aws ec2 describe-security-groups --filters Name=tag:Name,Values=novafabric
aws iam list-roles --query "Roles[?starts_with(RoleName,'novafabric-ssm-')]"
aws iam list-instance-profiles \
  --query "InstanceProfiles[?starts_with(InstanceProfileName,'novafabric-ssm-')]"
```

Every list must be empty. Run them in the region you deployed to (IAM is
global), and use your `name` if you changed it. Also delete what you created
around the example: NAT gateway, endpoints, key pair, snapshots, network.
**No such record exists yet**, so the labels on this page stay as they are.
