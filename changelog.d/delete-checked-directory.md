---
section: Security
---

- **`nova serve` run delete, `nova capsule delete` and the retention purge now erase only the
  directory they checked**, as `nova server` does. If it changes between the checks and the
  delete, nothing is erased: the API answers `409 run_changed`, the command exits 1 and the
  sweep records the capsule as skipped or failed. A linked entry in the capsule store is
  refused rather than deleted.
