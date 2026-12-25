---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask a named secret right after `Bearer` or `Basic`**
  (works today; redaction ruleset `v20`). In a line such as `Bearer password: x`, `bearer access_token="x"` or
  `Bearer --password x`, only the name was masked and the value stayed. Earlier releases have the same gap
  after `Bearer`, and after `Basic` for the `--name value` form.
