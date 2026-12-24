---
section: Fixed
---

- **A local WORM lock also protects a capsule whose directory is not named after its run**
  (experimental). `nova capsule delete`, the dashboard, `DELETE /v0/capsules/{run_id}`, bulk delete
  and `nova retention` refuse with `worm_hold` while any lock is active when the directory name and
  the manifest's `run_id` differ, or the manifest cannot be read. Make the two agree on the run it
  was captured as, or repair the manifest, then retry. Without an active lock nothing changes.
