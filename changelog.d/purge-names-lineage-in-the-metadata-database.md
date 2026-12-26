---
section: Fixed
---

- Deleting or purging a capsule no longer reports a complete delete when the PostgreSQL metadata
  database also holds lineage of the run and neither `NOVAFABRIC_POSTGRES_DSN` nor `NOVA_DSN` names
  that database (experimental). The delete now reads its lineage tables and names
  `postgresql-lineage` under `not_erased`, also in the answers of the delete routes, so
  `nova capsule delete` and `nova retention apply` exit 4. It removes nothing there: to have the
  lineage removed, set `NOVA_DSN` to that database and `NOVAFABRIC_PURGE_SHARED_LINEAGE=1`.
- A server delete by a caller with a tenant now names `postgresql-metadata-store` under `not_erased`
  when the capsule's folder is named for another run than its manifest says: it removes the folder
  name's rows only (experimental).
