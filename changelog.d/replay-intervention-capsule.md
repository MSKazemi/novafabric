---
section: Security
---

- **The capsule an intervention replay writes is now secret-scanned** (works today). Capture's
  secret scan runs over its files, including substituted values from the intervention file, and
  writes a `redaction-proof.json` there; `nova scan-secrets` can read it. The re-run workload is
  given the substitution as written. If the scan fails, the capsule is not kept and
  `replay_result.yaml` remains.
  Secrets in a check's name are masked too, and when the scan fails `replay_result.yaml`
  records that the capsule was removed (`intervention.output_capsule_removed`).
  The capsule is finalized like every other capsule: it gets evidence digests and, when
  signing is configured, a seal.
