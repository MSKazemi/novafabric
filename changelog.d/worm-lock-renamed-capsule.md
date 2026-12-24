---
section: Fixed
---

- **While a local WORM lock is active, a capsule whose directory is not named after the `run_id` in
  its manifest is not deleted** (experimental). `nova capsule delete`, the dashboard,
  `DELETE /v0/capsules/{run_id}` and bulk delete refuse with `worm_hold`, as `nova retention`
  already refuses such a capsule. To delete it, make the two agree on the run it was captured as,
  or wait until the lock ends. Without an active lock nothing changes.
