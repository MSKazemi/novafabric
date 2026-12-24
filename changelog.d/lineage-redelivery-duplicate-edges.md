---
section: Fixed
---

- `nova lineage consume` stored a `PRODUCED` or `SPAWNED_BY` edge again when its
  event was delivered twice. An edge with the same source, target and type is
  now written once, as `CONSUMED_BY` already was (works today).
