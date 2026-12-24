---
section: Fixed
---

- **A run's start time without a UTC offset is stored as UTC in Postgres.** The metadata store and
  `nova db migrate-to-postgres` let Postgres read it in the session's time zone, so on a server not
  set to UTC the run got a start time hours off and another place in the listing. Times with an
  offset were not affected. Rows already stored are not changed.
