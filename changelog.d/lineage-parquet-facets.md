---
section: Fixed
---
- **Lineage migration no longer drops edge facets and evidence references.** The deprecated
  Parquet path now carries `direction`, `emitter`, `facets` and `evidence_refs` in new optional
  columns, and the divergence check compares each edge record, not only which nodes are
  connected. When something cannot be carried (a file written by an earlier release, or a
  KuzuDB, Apache AGE or JanusGraph target, which keep the graph only), the result says so and
  names the fields. An edge with no emitter is no longer stamped with the installed version.
