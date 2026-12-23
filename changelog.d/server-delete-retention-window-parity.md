---
section: Security
---

- **Server and dashboard capsule deletes now apply retention windows (experimental).**
  `DELETE /v0/capsules/{run_id}`, `POST /v0/capsules/bulk-delete` and `nova serve`'s
  `DELETE /api/runs/{run_id}` refuse with `retention_window_active` a capsule younger than
  `retention_days` in any registry's `retention-policy.yaml` (an age that cannot be read counts
  as 0). Before, only `nova capsule delete` and `nova retention` applied the window. The
  dashboard route's `force=true` skips this check only; for the `/v0` routes use
  `nova capsule delete --force`.
- **Bulk delete and `nova serve`'s delete route finish a delete that was killed midway
  (works today),** after the same checks and under the same lock as
  `DELETE /v0/capsules/{run_id}`. A refused retry or a bulk `dry_run` changes nothing.
