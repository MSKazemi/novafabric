---
section: Changed
---

- **A seal check reads the NovaSeal log's entry hashes once per capsule, not twice** (works today). This is so for
  `nova verify`, the exports and the bulk commands with a local log. A log that changes between the two questions of
  one check is read again, as before, and the next capsule always reads it again. A log in Postgres, and a local one
  that is not in WAL mode, are still read twice.
