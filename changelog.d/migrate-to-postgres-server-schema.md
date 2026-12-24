---
section: Fixed
---

- **`nova db migrate-to-postgres` creates tables the server can use.** Into a database without the
  MetadataStore tables it created text id columns and reported `PASS`; the server then failed on
  first use, and `nova db upgrade --backend postgres` failed too (`operator does not exist: text =
  uuid`). The tables now have the server's column types. A row Postgres refuses, such as a run id
  that is not a UUID, is reported with exit code 1 instead of a traceback. If an earlier version
  created your tables, drop the four tables and run the command again: the SQLite file is unchanged.
