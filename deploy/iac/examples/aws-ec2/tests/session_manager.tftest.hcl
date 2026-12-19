# Offline tests for the opt-in Session Manager role. The AWS provider is MOCKED:
# no credential is read and no AWS API is called.

mock_provider "aws" {
  mock_data "aws_subnet" {
    defaults = {
      availability_zone = "eu-south-1a"
    }
  }

  mock_resource "aws_iam_instance_profile" {
    defaults = {
      name = "novafabric-ssm-mock"
    }
  }
}

variables {
  region               = "eu-south-1"
  vpc_id               = "vpc-0123456789abcdef0"
  subnet_id            = "subnet-0123456789abcdef0"
  ami_id               = "ami-0123456789abcdef0"
  novafabric_version   = "0.118.0"
  keep_disk_on_destroy = false
}

run "no_iam_resource_by_default" {
  command = plan

  assert {
    condition     = length(aws_iam_role.session_manager) + length(aws_iam_instance_profile.session_manager) == 0
    error_message = "the instance must get no AWS identity unless asked."
  }
}

run "session_manager_attaches_the_created_profile" {
  command = apply

  variables {
    enable_session_manager = true
  }

  assert {
    condition     = aws_instance.server.iam_instance_profile == "novafabric-ssm-mock"
    error_message = "the instance must use the profile this example created."
  }

  assert {
    condition     = length(jsondecode(aws_iam_role_policy.session_manager[0].policy).Statement[0].Action) == 5
    error_message = "the role allows the five Session Manager actions only."
  }
}

run "two_profiles_are_refused" {
  command = plan

  variables {
    enable_session_manager = true
    iam_instance_profile   = "someone-elses-profile"
  }

  expect_failures = [aws_instance.server]
}
