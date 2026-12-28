---
section: Fixed
---
- **Lineage migration no longer drops edge facets and evidence references.** The deprecated
  Parquet path now carries `direction`, `emitter`, `facets` and `evidence_refs` in new optional
  columns, and the divergence check compares each edge record, not only which nodes are
  connected. When something cannot be carried (a file written by an earlier release, or a
  KuzuDB, Apache AGE or JanusGraph target, which keep the graph only), the result says so and
  names the fields. An edge with no emitter is no longer stamped with the installed version,
  and one with no confidence is recorded as `observed`, as `nova lineage import` does.
- **`nova lineage-store migrate` has a new result status and a new cause of exit 2.** It prints
  `incomplete` instead of `ok`, with exit 0, when something was not carried. It now exits 2 when
  the target holds a different record under the same `edge_id`, for example one an earlier
  release migrated without its facets. Migrate into a new `--db` file in that case. A script
  that reads the word `ok` or reruns into an old file needs to allow for both.
