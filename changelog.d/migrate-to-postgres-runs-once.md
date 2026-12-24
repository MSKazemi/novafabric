---
section: Fixed
---

- **`nova db migrate-to-postgres` migrates runs that have no start time, and adds no run twice.**
  One such run stopped the whole migration with a traceback on the server's tables. It is now stored
  with the time of the migration, as the server does for a run registered without one. A run already
  in Postgres under another start time was added a second time; it is now skipped.
