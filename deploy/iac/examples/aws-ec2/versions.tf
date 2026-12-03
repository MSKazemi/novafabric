# EXPERIMENTAL example: one EC2 instance wired to the provider-neutral module.
# CI runs `tofu init -backend=false`, `tofu validate` and `tofu test` against a
# mock provider on it; it has never been applied by this project. Applying it
# creates billed AWS resources.
terraform {
  # 1.12: prevent_destroy is set from a variable (keep_disk_on_destroy).
  required_version = ">= 1.12.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }
}

provider "aws" {
  region = var.region
}
