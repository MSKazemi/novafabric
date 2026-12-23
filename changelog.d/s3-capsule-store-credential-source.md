---
section: Fixed
---

- **The experimental S3 capsule store no longer takes `NOVA_S3_ACCESS_KEY` / `NOVA_S3_SECRET_KEY`.**
  When those were set in the server's environment, they were used instead of the AWS credential
  sources the documentation names, and renewed AWS credentials were never picked up. Upgrade step:
  if your server relied on these two variables, give it `AWS_ACCESS_KEY_ID` /
  `AWS_SECRET_ACCESS_KEY`, an AWS credentials file or a role. The default filesystem store is
  unchanged.
