---
section: Fixed
---

- **A `consumed` lineage edge with a non-object `artifact_ref` no longer makes its capsule unreadable to the
  lineage migration.** That line is counted as skipped and the capsule's other edges are kept.
