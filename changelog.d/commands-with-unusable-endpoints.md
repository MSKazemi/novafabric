---
section: Fixed
---

- **Commands end soon, with a message, when a database, S3 endpoint or URL cannot be used** (works today).
  - A Postgres host that does not answer held a command for 130 seconds per address. `nova migrate-to-postgres`,
    `nova db migrate-to-postgres`, `nova db upgrade`, `nova doctor --check-storage`, `nova backup create --profile pg`,
    the restore of such a set, and every command that opens a seal log in Postgres now wait 30 seconds. A
    `connect_timeout` in the DSN, `PGCONNECT_TIMEOUT` or a libpq service still decides if you set one.
  - `nova storage validate` and `nova export-blob --dest s3://…` wait 10 seconds, not 60, for each attempt to connect.
    The number of attempts is unchanged.
  - `nova verify`, `nova ledger verify` and `nova seal log verify` ended in a traceback when the seal log's database did
    not answer. They now say `the seal log cannot be reached`, which is not a finding against the capsule or the log.
  - `nova db upgrade --backend postgres` printed a traceback for a DSN it could not use. It now names the variable and
    the problem.
  - `nova server revoke-token --server` and `nova export-evidence --timestamp-url` ended in a traceback for a malformed
    URL, which could show a part of its password. The line `Requesting RFC 3161 timestamp from …` no longer shows a
    password in the URL either. A malformed TSA URL no longer stops the next one in `tsa_urls` from being tried.
