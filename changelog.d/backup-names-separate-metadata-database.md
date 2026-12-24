---
section: Fixed
---

- **`nova backup create` names a metadata store it does not save.** With the metadata store in a
  Postgres database other than the dumped one, the set lacked it without a word. The coverage
  table now has a `metadata-postgres` row. The row for a seal log in Postgres no longer says that
  the pg profile covers it, which holds only when both are in the same database.
