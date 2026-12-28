---
section: Security
---

- **Server deletes left more of a deleted run's text in the databases.** The server and dashboard
  delete routes now overwrite the deleted rows, then merge the search index and empty the
  write-ahead logs, in the background and once for deletes that arrive together. This reduces what
  is left and may not remove all of it. An interrupted `nova retention apply` now rewrites the
  databases before it ends. After a kill, a failure or a server delete, the next pass runs `VACUUM`,
  also with nothing to purge; other writers wait while it copies a database.
