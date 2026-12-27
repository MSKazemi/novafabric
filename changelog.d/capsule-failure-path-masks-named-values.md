---
section: Security
---

- **A capsule whose finalization fails masks the values that a flag or a name marks, at any depth.** The
  manifest written with the failure reason now gets the same masking by flag, by key and by name as the
  manifest of a capsule that finalizes. Capsules written earlier are unchanged: check the `capsule.yaml` of
  a capsule with `metadata.finalization_error`.
