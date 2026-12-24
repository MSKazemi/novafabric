---
section: Fixed
---
- **A password in a mistyped address is no longer printed** (works today). `nova
  migrate-to-postgres` and `nova db migrate-to-postgres` quoted the part of the DSN that the
  Postgres driver could not parse, password included; the message now names only the host and
  database. A URL given as a path to
  `nova events tail --log` (or `NOVA_EVENTS_LOG`), `nova support-bundle --output`, `nova collector
  rebuild --target` / `--report`, `nova migrate-to-postgres --source` / `--log` or `nova db
  migrate-to-postgres --source` / `--report` is refused with exit 2 and is not shown. The bundle and the rebuild used to create a directory of that name.
