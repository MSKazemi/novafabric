---
section: Added
---

- **AWS EC2 example: Session Manager role, Compose bootstrap, cost estimate and runbook
  (experimental, not verified on AWS).** `enable_session_manager` (off by default) makes the
  `aws-ec2` OpenTofu example create a role limited to Session Manager.
  `deploy/iac/compose-bootstrap.sh` starts a verified Compose release bundle on the data volume.
  `scripts/aws_ec2_cost_estimate.py` adds up rates you supply; it ships no price. See
  [NovaFabric on one AWS EC2 instance](docs/ops/aws-ec2.md). Nothing was run against AWS.
