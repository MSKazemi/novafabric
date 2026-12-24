---
section: Changed
---

- **`/readyz` says when NovaFabric cannot store anything** (experimental). Two new checks: `disk_space`
  (a volume of the capsule store, the audit log or `registry.db`, with the Postgres backend too, is full) and `storage_writable` (one
  of them is read-only). They report `degraded`, in the body, in `nova_readyz_check_status` (0) and in the
  log with the path. The status stays 200, so stored capsules can still be read; only a database or
  schema failure gives 503. If you alert on the status code alone, also alert on the new checks.
- **An upload to a full server is refused clearly.** `POST /v0/capsules` answers 507 `storage_full`, or
  503 `storage_not_writable` on a read-only volume, instead of 500. When the temporary directory is
  full it is 507 too, not a 400 that blames the client. Nothing is left behind: a small upload used to leave its
  `.spool` file on the full volume until a later restart.
- **A volume that fills up no longer stops reads.** SQLite could not open the registry on a full volume, so
  the run list failed and every API key was refused. Both servers now keep the registry open while they run.
  Once it is idle they move its latest commits from `registry.db-wal` into `registry.db`, and they log an error when
  the file, or a `-wal` or `-shm` file beside it, is replaced or deleted under them, and then leave it alone until
  they are started again. Still stop the server before you copy or replace `registry.db`, or use
  `nova backup create`: the pages that said only "back up `registry.db`" now say so.
- **A delete on a full server is refused clearly.** `DELETE /v0/capsules/{run_id}`, the bulk delete and the dashboard say
  `storage_full` (507) or `storage_not_writable` (503), and the capsule is kept. It was a bare 500. A delete needs a
  little free space itself, so make some first. If the capsule was deleted and only its audit entry could
  not be written, the answer is `audit_append_failed`.
- **A locked registry no longer holds up requests with an API key.** Recording when a key was last used waited up to
  5 seconds for the lock, and `/livez` with it. It is now skipped and tried again at the next request.
- **A slow database or volume no longer holds up `/livez`.** The readiness checks ran where the
  liveness answer is given, so an unreachable database could get the pod restarted.
