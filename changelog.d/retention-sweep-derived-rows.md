---
section: Fixed
---

- `nova retention apply` (experimental): a `purge`, and `nova capsule delete`, also removes the run's lineage rows,
  local metadata-store rows and query-cache row, then runs `VACUUM` once on those SQLite
  databases so the deleted text does not stay on free pages. `VACUUM` takes time and free
  disk in proportion to the database size (4.9 s measured for a 183 MB search index); a
  database that cannot be scrubbed is named on stderr. Not covered: a PostgreSQL metadata
  store and non-SQLite lineage backends. The server and dashboard delete routes remove the
  same rows but do not run `VACUUM`.
