# Offline tests for the AWS example: a configuration change must never take the
# capsules with it.
#
# The AWS provider is MOCKED: OpenTofu never starts the real provider, so no
# credential is read and no AWS API is called. `command = apply` below only
# records fake objects in the test's own temporary state.
#
# Mock providers do not model provider-side replacement, so these tests assert
# the inputs to that decision: after creation the instance ignores user_data
# and never replaces itself for it, and the data volume keeps its identity and
# size whatever changes in the host configuration.

mock_provider "aws" {
  mock_data "aws_subnet" {
    defaults = {
      availability_zone = "eu-south-1a"
    }
  }

  # Fixed IDs, so a later run can tell the same object from a replaced one
  # (a replaced object's ID is unknown at plan time).
  mock_resource "aws_ebs_volume" {
    defaults = {
      id = "vol-0123456789abcdef0"
    }
  }

  mock_resource "aws_instance" {
    defaults = {
      id = "i-0123456789abcdef0"
    }
  }
}

variables {
  region             = "eu-south-1"
  vpc_id             = "vpc-0123456789abcdef0"
  subnet_id          = "subnet-0123456789abcdef0"
  ami_id             = "ami-0123456789abcdef0"
  novafabric_version = "0.109.0"
  # false only so that the test can clean up its own mock objects; the
  # default (true) protects the volume with prevent_destroy.
  keep_disk_on_destroy = false
}

run "create" {
  command = apply

  assert {
    condition     = strcontains(aws_instance.server.user_data, "/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_vol0123456789abcdef0")
    error_message = "the host must mount the data volume by its stable NVMe ID."
  }

  assert {
    condition     = aws_ebs_volume.data.encrypted && aws_ebs_volume.data.availability_zone == "eu-south-1a"
    error_message = "the data volume must be encrypted and in the subnet's zone."
  }

  assert {
    condition     = aws_instance.server.root_block_device[0].volume_size == 20
    error_message = "the root volume holds only the OS (os_disk_gib)."
  }

  assert {
    condition     = aws_instance.server.user_data_replace_on_change == false
    error_message = "a user_data change must never replace the instance."
  }

  assert {
    condition     = aws_volume_attachment.data.stop_instance_before_detaching
    error_message = "the volume must be detached only from a stopped instance."
  }
}

run "a_hostname_or_oidc_change_keeps_the_instance_and_the_volume" {
  command = plan

  variables {
    public_hostname = "nova.internal.example"
    oidc_issuer_url = "https://login.example.com"
    oidc_audience   = "novafabric"
  }

  assert {
    condition     = !strcontains(aws_instance.server.user_data, "nova.internal.example")
    error_message = "user_data must be ignored after creation; the change is applied on the host instead."
  }

  assert {
    condition     = aws_instance.server.id == "i-0123456789abcdef0"
    error_message = "a configuration change must not replace the instance."
  }

  assert {
    condition     = aws_ebs_volume.data.id == "vol-0123456789abcdef0" && aws_ebs_volume.data.size == 50
    error_message = "a configuration change must not touch the data volume."
  }
}

run "a_version_change_keeps_the_volume" {
  command = plan

  variables {
    novafabric_version = "0.110.0"
  }

  assert {
    condition     = !strcontains(aws_instance.server.user_data, "0.110.0")
    error_message = "an upgrade is applied on the host, not by re-rendering user_data."
  }

  assert {
    condition     = aws_ebs_volume.data.id == "vol-0123456789abcdef0"
    error_message = "an upgrade must not touch the data volume."
  }
}
