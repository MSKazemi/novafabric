---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask secrets in percent-encoded JSON and the password of a
  percent-encoded URL** (works today; redaction ruleset `v20`). `?filter=%7B%22password%22%3A%22…%22%7D` and
  `?url=postgresql%3A%2F%2Fnova%3A…%40db` kept the secret. Earlier releases have the same gap, so check bundles and
  exports made by one before you pass them on.
