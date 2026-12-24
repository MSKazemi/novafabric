---
section: Added
---

- **`nova capsule delete` records a refusal by the retention window in the audit log** (experimental),
  as a `run.index_delete_refused` entry with the typed and the measured age. Refusals by a hold, a WORM
  lock or a seal were already recorded.
