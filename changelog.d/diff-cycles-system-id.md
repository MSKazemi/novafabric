---
section: Changed
---

- **`nova diff --cycles` checks which system a bundle comes from (experimental).** A bundle with a
  run whose capsule names another system than the cycle is refused. A bundle with a run that names
  none is listed as unknown (`previous_bundle_names_no_system`, `current_bundle_names_no_system`),
  so `--assert-no-regressions` now exits 2, not 0, for runs captured without a system identifier.
  Capture them with `nova capture --system-id`.
