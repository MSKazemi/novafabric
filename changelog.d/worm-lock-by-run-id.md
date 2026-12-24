---
section: Fixed
---

- **A local WORM lock also protects a capsule whose directory is not named after its run**
  (experimental). `nova capsule delete`, the dashboard, `DELETE /v0/capsules/{run_id}`, bulk delete
  and `nova retention` now look for an unexpired lock on the directory name and on the `run_id` in
  the manifest, and refuse with `worm_hold`. When the manifest is missing, unreadable, damaged or
  without a `run_id`, they refuse while any lock is active, because it may be this capsule's: repair
  the manifest, then retry. Without an active lock nothing changes.
