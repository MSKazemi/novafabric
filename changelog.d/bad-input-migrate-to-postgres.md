---
section: Fixed
---
- **The two `migrate-to-postgres` commands refuse a bad source or output file before they migrate**
  (works today). `nova migrate-to-postgres --log` and `nova db migrate-to-postgres --report` exit 2
  when the file cannot be written; they used to fail with a traceback after the rows were committed.
  Naming the source database there is refused too: the log was appended to it, and the report
  replaced it. A damaged source, a registry table with other columns, text that is not UTF-8 and a
  row Postgres refuses are reported in one line (exit 2; exit 1 for a row refused in
  `nova db migrate-to-postgres`) without the row's data. A database with no registry table is no
  longer reported as a successful dry run.
