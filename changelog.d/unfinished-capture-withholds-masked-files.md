---
section: Fixed
---

- **A capture that could not finish masking no longer keeps unmasked values.** With `--masker`,
  `--masking-config`, `.novafabric/masking.yaml` or `--pii-subject`, a Ctrl-C or a full disk after the
  workload but before masking finished ran only the built-in secret rules and reported the streams as
  redacted; a full disk while the maskers were writing could leave a finished capsule with unmasked
  values. The files the maskers read are now withheld, and the message says so. `nova doctor --recover`
  does the same for such a run. A value only a masker catches may be in capsules that earlier releases
  wrote this way: check captures that were interrupted or ran out of disk space, and delete them.
