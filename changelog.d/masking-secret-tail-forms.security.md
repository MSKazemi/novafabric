---
section: Security
---

- **More forms of a secret are masked** (rule pack `0.15.4`, ruleset `v24`, experimental): a value
  joined to its name by `_` that starts with a long hex run (`password_<hex>-<secret>`), where the
  part after the run stayed readable, and the AWS secret access key of a
  `{"name": "AWS_SECRET_ACCESS_KEY", "value": …}` pair. A new rule, `password-field`, masks the value
  under a quoted key that ends in `password`, `passwd` or `passphrase` (`{"password": "…"}`), which
  capsules and `nova redact` kept; it needs 8 characters or more with a letter and a digit. In support
  bundles, `nova serve` records and
  SIEM exports also a quoted value that starts with `;` followed by a space or cut off before its
  closing quote, and a single-quoted value that holds an apostrophe. Capsules and bundles written
  before are not changed.
