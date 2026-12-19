# EXPERIMENTAL: thin AWS wiring of the provider-neutral module. Validated
# offline in CI; never applied by this project. See README.md for costs.

module "server" {
  source = "../../modules/novafabric-single-host"

  name                    = var.name
  novafabric_version      = var.novafabric_version
  package_index_url       = var.package_index_url
  backend                 = var.backend
  postgres_dsn_secret_ref = var.postgres_dsn_secret_ref
  workers                 = var.workers
  admin_cidrs             = var.admin_cidrs
  client_cidrs            = var.client_cidrs
  allow_public_https      = var.allow_public_https
  public_hostname         = var.public_hostname
  instance_size           = var.instance_size
  disk_gib                = var.disk_gib
  # The capsules live on the dedicated data volume below, found by its NVMe ID
  # (Nitro instance types expose an EBS volume as
  # /dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol<id without the dash>).
  data_device     = "/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_${replace(aws_ebs_volume.data.id, "-", "")}"
  oidc_issuer_url = var.oidc_issuer_url
  oidc_audience   = var.oidc_audience
  labels          = var.labels
}

locals {
  instance_types = {
    small  = "t3.medium"
    medium = "m7i.xlarge"
    large  = "m7i.2xlarge"
  }

  # One security-group rule per (neutral rule, CIDR). Empty by default.
  ingress = {
    for item in flatten([
      for rule in module.server.ingress_rules : [
        for cidr in rule.cidrs : {
          key  = "${rule.name}-${cidr}"
          rule = rule
          cidr = cidr
        }
      ]
    ]) : item.key => item
  }

  egress = merge(
    {
      for item in setproduct(var.egress_cidrs, [80, 443]) :
      "packages-${item[1]}-${item[0]}" => { cidr = item[0], port = item[1] }
    },
    {
      for cidr in var.postgres_cidrs :
      "postgres-${cidr}" => { cidr = cidr, port = 5432 } if var.backend == "postgres"
    },
  )

  tags = merge(module.server.labels, { Name = var.name })
}

resource "aws_security_group" "server" {
  name_prefix = "${var.name}-"
  description = "NovaFabric single host (experimental). No ingress unless CIDRs are named."
  vpc_id      = var.vpc_id
  tags        = local.tags

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_vpc_security_group_ingress_rule" "server" {
  for_each = local.ingress

  security_group_id = aws_security_group.server.id
  description       = each.value.rule.description
  ip_protocol       = each.value.rule.protocol
  from_port         = each.value.rule.port
  to_port           = each.value.rule.port
  cidr_ipv4         = strcontains(each.value.cidr, ":") ? null : each.value.cidr
  cidr_ipv6         = strcontains(each.value.cidr, ":") ? each.value.cidr : null
  tags              = local.tags
}

resource "aws_vpc_security_group_egress_rule" "server" {
  for_each = local.egress

  security_group_id = aws_security_group.server.id
  description       = "outbound tcp/${each.value.port}"
  ip_protocol       = "tcp"
  from_port         = each.value.port
  to_port           = each.value.port
  cidr_ipv4         = strcontains(each.value.cidr, ":") ? null : each.value.cidr
  cidr_ipv6         = strcontains(each.value.cidr, ":") ? each.value.cidr : null
  tags              = local.tags
}

# The subnet's availability zone: the data volume must be created in it.
data "aws_subnet" "selected" {
  id = var.subnet_id
}

# Capsules, the SQLite registry and the server token live on this volume, not
# on the root volume, so they survive any replacement of the instance (a new
# AMI, a new instance type, an explicit `tofu apply -replace`).
# keep_disk_on_destroy (default true) sets prevent_destroy: a plan that would
# delete the volume is refused, `tofu destroy` included.
resource "aws_ebs_volume" "data" {
  availability_zone = data.aws_subnet.selected.availability_zone
  size              = module.server.sizing.disk_gib
  type              = "gp3"
  encrypted         = true
  tags              = merge(local.tags, { Name = "${var.name}-data" })

  lifecycle {
    # A variable here needs OpenTofu >= 1.12 (see versions.tf).
    prevent_destroy = var.keep_disk_on_destroy
  }
}

resource "aws_volume_attachment" "data" {
  device_name = "/dev/sdf"
  volume_id   = aws_ebs_volume.data.id
  instance_id = aws_instance.server.id

  # Stop the instance before detaching (for example when it is replaced), so
  # the filesystem is unmounted cleanly instead of being pulled from under it.
  stop_instance_before_detaching = true
}

# Opt-in identity for Session Manager: the five actions AWS documents for a
# minimal Session Manager instance role, and nothing else. No KMS, S3 or log
# permission; add those yourself if you turn on session logging. These actions
# are granted on "*", as in the AWS documentation.
resource "aws_iam_role" "session_manager" {
  count = var.enable_session_manager ? 1 : 0

  name_prefix = "${var.name}-ssm-"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
  tags = local.tags
}

resource "aws_iam_role_policy" "session_manager" {
  count = var.enable_session_manager ? 1 : 0

  name = "session-manager"
  role = aws_iam_role.session_manager[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "ssm:UpdateInstanceInformation",
        "ssmmessages:CreateControlChannel",
        "ssmmessages:CreateDataChannel",
        "ssmmessages:OpenControlChannel",
        "ssmmessages:OpenDataChannel",
      ]
      Resource = "*"
    }]
  })
}

resource "aws_iam_instance_profile" "session_manager" {
  count = var.enable_session_manager ? 1 : 0

  name_prefix = "${var.name}-ssm-"
  role        = aws_iam_role.session_manager[0].name
  tags        = local.tags
}

resource "aws_instance" "server" {
  ami                         = var.ami_id
  instance_type               = coalesce(var.instance_type, local.instance_types[module.server.sizing.tier])
  subnet_id                   = var.subnet_id
  vpc_security_group_ids      = [aws_security_group.server.id]
  associate_public_ip_address = var.associate_public_ip_address
  key_name                    = var.key_name
  iam_instance_profile        = var.enable_session_manager ? aws_iam_instance_profile.session_manager[0].name : var.iam_instance_profile

  # Rendered by the neutral module; it carries secret NAMES only. cloud-init
  # reads it on first boot only, so a later change (a new version, hostname or
  # OIDC setting) is applied on the host in place (docs/ops/infrastructure-as-code.md),
  # never by replacing the instance: see lifecycle below.
  user_data                   = module.server.user_data
  user_data_replace_on_change = false

  # IMDSv2 only, and not reachable from containers one hop further away.
  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  # The root volume holds only the OS, the virtualenv and the configuration;
  # every piece of evidence is on aws_ebs_volume.data.
  root_block_device {
    volume_size           = var.os_disk_gib
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
    tags                  = local.tags
  }

  tags = local.tags

  lifecycle {
    ignore_changes = [user_data]

    precondition {
      condition     = var.iam_instance_profile == null || !var.enable_session_manager
      error_message = "set iam_instance_profile or enable_session_manager, not both: an instance has one profile."
    }
  }
}
