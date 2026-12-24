---
section: Fixed
---

- **Commands given an unusable database or directory now say so instead of failing with a
  traceback or reporting success.** `nova search`, `nova rollback`, `nova server api-key list`,
  `nova server list-scim-events` and `nova server usage export|reconcile` exit `2` when the database path
  (`--db-path`, `--db` for `rollback`, or the default registry) is a directory or not a SQLite database. `nova session list|import`
  exit `2` when `--session-dir` is a file. `nova audit map|report|bundle|coverage` exit `2` when
  `--data-dir` is not an existing directory; before, `report` and `bundle` exited `0` with an
  empty result. A script that passed a missing `--data-dir` must now create it or drop the option.
