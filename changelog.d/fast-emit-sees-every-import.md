---
section: Fixed
---

- **`nova capture --fast-emit` records an SDK however the workload loads it, and says when it could
  not** (works today). SDKs loaded through another import finder, after a reset of `sys.meta_path`
  or a second time were missed. An SDK that is still not patched when the process ends counts as a
  lost record in `capture-health.json`. Each nested import takes two more stack frames with this
  flag.
