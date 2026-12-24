---
section: Added
---

- Deleting or purging a capsule now also removes its run from a PostgreSQL metadata store, for the
  tenant set in the new `NOVAFABRIC_METADATA_TENANT_ID`, and from the KuzuDB lineage file of
  `nova lineage consume` (experimental). A store that is unreachable, busy or refuses is still named
  under `not_erased` and never blocks the delete for long. Without the setting the PostgreSQL store
  is named as before. Both stores keep the run, and are named, when the manifest names another run
  than the directory or a legal hold or WORM lock covers the run. A bulk delete and
  `nova retention apply` purge up to 200 capsules together. Capsule stores that share one of these
  stores are not compared: give each its own metadata tenant and lineage file.
