---
section: Fixed
---

- **The docs no longer say that `nova server --backend postgres` keeps its data in Postgres.** The
  `/v0` routes use the SQLite `registry.db` and the capsule directory with either backend, and an
  upload adds no metadata row, so back up the server's data directory. Nothing in the server
  changed. See [What is stored where](docs/ops/server-deployment.md#what-is-stored-where).
