---
section: Changed
---

- **A first `nova serve` or `nova server start` prints no warning when nothing is wrong** (experimental).
  `nova serve` no longer reports missing HTTP metrics, which its extra does not include, and in a new
  home it says how to record the first run instead of warning that the capsule directory does not
  exist. `nova server start` logs the missing migration stamp of its own SQLite registry as
  information. The warnings stay where they mean something: a capsule directory you named, a
  PostgreSQL database, and metrics missing from a `[server]` install.
