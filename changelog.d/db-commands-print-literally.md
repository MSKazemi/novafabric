---
section: Fixed
---

- **`nova db`: paths and messages are printed as written.** A source, database or report path containing
  brackets such as `[/x]` no longer ends `nova db migrate-to-postgres` or `nova db upgrade` with a
  traceback, and the hint for a missing `alembic` now names `novafabric[server]` in full.
