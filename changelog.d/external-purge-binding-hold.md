---
section: Fixed
---

- **The purge of metadata and lineage rows that follows a delete now asks about binding holds.** A
  `legal_hold: true` retention binding that matches the deleted capsule when that purge runs keeps
  its rows in the configured PostgreSQL metadata store and the lineage stores, as a registry hold
  does; the delete then names those stores as not erased. The rows also stay when a retention
  policy cannot be read, or when a binding holds and the capsule could not be read well enough to
  match it. No command removes the rows later. The
  warning in the log says why they were kept, also when a sweep keeps them.
- **The Python `delete_runs` no longer removes the metadata rows of a capsule that is gone while a
  `legal_hold: true` retention binding is enabled**, because what the binding matches can no longer
  be told.
