---
section: Fixed
---

- **A GCS WORM receipt (experimental) reports only a retention date the bucket holds.** Without a retention policy
  `locked_until` is now `null`, not a date computed from `retention_days`, and the finance retention export does not
  count such a receipt as a lock: the run's row stays not complete and says the receipt records none.
