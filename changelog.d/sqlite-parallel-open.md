---
section: Fixed
---

- **Opening a local SQLite store from several processes at once no longer fails on a new or older
  database.** The signing WAL, promotion-policy, DEK, erasure-queue and ingest-tracker stores wait for
  the switch to WAL mode (`database is locked`), upgrades of the registry, API-key and signing-WAL
  tables accept a column another process just added (`duplicate column name`), and the server's
  bootstrap of the default workspace no longer raises a unique constraint error. Where the filesystem
  refuses WAL mode, those five stores keep the current journal mode, now with a warning.
