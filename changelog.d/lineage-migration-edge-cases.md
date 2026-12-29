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
  divergence, also when another line of the same `edge_id` omits it, and so is an artifact's
  `capsule_run_id` that only the artifact ref states. The same holds for a `consumed` line that is
  dropped as a repeat of another one: what it states is compared. `not_carried` lists a limited number of
  unknown keys.
- **A Parquet migration no longer stores an empty `schema_version`, `confidence` or `direction`
  as the default.** It is kept as it is, as a capsule migration keeps it, so the two migrations of
  one line no longer diverge. Both migrations name it in `not_carried`, so the result reads
  `incomplete`. In a file written by an older release, which has no `direction` column, an empty
  `confidence` can also mean that the line had none: the default is used there, and `confidence`
  is named.
