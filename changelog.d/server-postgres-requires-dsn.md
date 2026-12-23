---
section: Fixed
---

- **The server refuses the postgres backend without a DSN.** `nova server start --backend postgres`
  with `NOVAFABRIC_POSTGRES_DSN` unset or blank used to start, report `postgres`, and write its data
  to a new SQLite `registry.db`. It now exits `2` and creates no database. If a deployment relied on
  this, set the DSN, or select the `sqlite` backend to keep using the SQLite data.
