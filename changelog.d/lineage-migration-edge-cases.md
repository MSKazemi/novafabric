---
section: Fixed
---

- **Lineage migration handles invalid and unusual input without a false result.** A `null`, number
  or list in a text field of an edge is no longer stored as the text `None` or similar: the default
  is used and the field is named in `not_carried`, so the result reads `incomplete`. A Parquet
  migration refuses a row whose `edge_id` or `edge_type` is not text. A non-object `artifact_ref`,
  or an id that is a list or an object, is refused with a message instead of a traceback. A run
  endpoint that carries only its `ref` no longer makes a Parquet file unreadable.
- **A lineage migration no longer adds unused nodes for edges the target already holds**, and a
  Parquet migration and a capsule migration of the same lines no longer diverge on the capsule
  that only one of them knows. An artifact whose capsule is unknown is named as `capsule_run_id`
  in `not_carried`. A `capsule_run_id` that the source states and the target lacks is now a
  divergence. `not_carried` lists a limited number of unknown keys.
