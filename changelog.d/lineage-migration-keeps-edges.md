---
section: Fixed
---

- **Lineage migration from the object capsule store keeps every edge and its fields
  (experimental).** `migrate_from_ocs` dropped `facets`, `emitter` and `evidence_refs`, so a run
  that consumed an asset both while approved and after revocation was migrated as one edge, and of
  the edges without an `edge_id` only the first was stored. Re-run the migration into an empty
  target to restore them.
