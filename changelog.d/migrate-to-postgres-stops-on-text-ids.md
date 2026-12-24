---
section: Fixed
---

- **`nova db migrate-to-postgres` stops on tables the server cannot use.** When an earlier version
  had created the tables with text ids, it copied into them and reported `PASS`, and the server
  failed on first use. It now names those tables and exits 2 before it copies or changes anything;
  it never drops them. A connection lost part-way is reported as that, with exit code 2, not as a
  row Postgres refused.
