---
section: Fixed
---

- **`nova restore` works from the NovaFabric image into PostgreSQL 16.** The image has the
  PostgreSQL 17 client, whose `pg_restore` sends a setting that servers before 17 reject, so every
  restore of a pg set into the PostgreSQL 16 of our own Compose stack failed, `--force` included.
  The restore now runs again without that setting. A failed restore still leaves the database unchanged.
