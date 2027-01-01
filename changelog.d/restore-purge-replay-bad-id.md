---
section: Fixed
---

- **One malformed purge record no longer stops `nova restore` from removing the rows of the other
  purged runs.** An `item_id` that is not a folder name failed the whole `capsule-erasure-replay`
  step.
