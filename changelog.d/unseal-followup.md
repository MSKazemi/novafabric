---
section: Fixed
---

- **An interrupted `nova redact --force-unseal` can be finished.** Running `nova redact` again moves
  the left-over `evidence_digests` out of `capsule.yaml` and records where it went. The command says
  what to do when it cannot, and warns where the filesystem cannot lock the capsule directory. A
  dangling `.seal` link is reported as a failed verification. Until an interrupted unseal is
  finished, the dashboard redact route answers `409`.
