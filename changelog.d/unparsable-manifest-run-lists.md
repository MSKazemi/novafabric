---
section: Fixed
---

- **One capsule with a `capsule.yaml` that cannot be parsed no longer fails the run lists or
  crashes `nova verify`.** On a host with a NovaSeal log, such a capsule with no `.seal/` is
  reported as `seal_invalid` (`nova verify` says tampered, and the exports refuse it), because
  nothing tells whether it was sealed. The other runs are listed as before.
