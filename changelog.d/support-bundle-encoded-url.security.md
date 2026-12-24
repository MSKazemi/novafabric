---
section: Security
---

- **Support bundles, `nova serve` error logs and SIEM exports mask a secret parameter in a percent-encoded URL** (works
  today; redaction ruleset `v19`). A URL inside the parameter of another, such as
  `?next=%2Fcb%3Fa%3D1%26token%3D…`, kept its value, whatever the secret parameter was called. Earlier releases have
  the same gap, so check bundles and exports made by one before you pass them on.
