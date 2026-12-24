---
section: Changed
---

- **`/readyz` says not ready when NovaFabric cannot store anything.** Two new checks: `disk_space`
  (a volume of the capsule store, the audit log or the registry is full) and `storage_writable` (one
  of them is read-only). It answered 200 while every write failed. The path is in the log, not in the
  answer. `/livez` is unchanged, so Kubernetes does not restart the pod; it does stop sending it requests.
- **A slow database or volume no longer holds up `/livez`.** The readiness checks ran where the
  liveness answer is given, so an unreachable database could get the pod restarted.
