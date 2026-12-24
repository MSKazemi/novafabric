---
section: Security
---

- **The docs now say that `nova server` does not secret-scan uploaded capsules.** `POST /v0/capsules`
  stores a capsule as the client sent it. Secret scanning is the producer's step, so give the
  `writer` role to clients you trust to redact. No behaviour change.
