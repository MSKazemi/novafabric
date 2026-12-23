---
section: Fixed
---

- The server and dashboard capsule delete routes now remove the run's local lineage, metadata-store
  and query-cache rows, as `nova capsule delete` does; a row that cannot be removed keeps the
  capsule. They do not `VACUUM`, so deleted text can remain on free database pages.
