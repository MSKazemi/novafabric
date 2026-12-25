---
section: Fixed
---
- Bad input to `server start`, `serve`, `capture`, `experiment run`, `lineage consume`, `doctor
  --recover`, `events tail` and the `nova server` identity commands is refused with one error line
  instead of a traceback or a silent default: a host, name or value that is empty or not UTF-8,
  an empty `--since`, `--from`, `--session-id` or path option, and a `NOVAFABRIC_POSTGRES_DSN`
  libpq cannot read. `serve --insecure --host ""` no longer binds every interface. A stored server
  or dashboard token that no HTTP header can carry is no longer used. `issue-token --roles ""` is
  refused, as `api-key create` already refused it.
