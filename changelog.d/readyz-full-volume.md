---
section: Changed
---

- **`/readyz` says when NovaFabric cannot store anything.** Two new checks: `disk_space`
  (a volume of the capsule store, the audit log or the registry is full) and `storage_writable` (one
  of them is read-only). They report `degraded`, in the body, in `nova_readyz_check_status` (0) and in the
  log with the path. The status stays 200, so stored capsules can still be read; only a database or
  schema failure gives 503. If you alert on the status code alone, also alert on the new checks.
- **An upload to a full server is refused clearly.** `POST /v0/capsules` answers 507 `storage_full`, or
  503 `storage_not_writable` on a read-only volume, instead of 500. When the temporary directory is
  full it is 507 too, not a 400 that blames the client. Nothing is left behind: a small upload used to leave its
  `.spool` file on the full volume until a later restart.
- **A volume that fills up no longer stops reads.** SQLite could not open the registry on a full volume, so
  the run list failed and every API key was refused. Both servers now keep the registry open while they run.
- **A slow database or volume no longer holds up `/livez`.** The readiness checks ran where the
  liveness answer is given, so an unreachable database could get the pod restarted.
