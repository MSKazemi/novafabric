---
section: Fixed
---

- **An append to a Postgres seal log is always committed.** When the same connection had read the
  log before, `append` returned the entry as logged but never committed it: the leaf was lost when
  the log was closed, and other sealers waited on its lock until then. The SQLite log was not
  affected.
