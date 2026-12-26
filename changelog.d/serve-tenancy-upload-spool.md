---
section: Security
---

- **The multi-tenant refusal and the `tenancy_posture` check of `/api/doctor` now name the upload
  spool.** `nova server` streams and extracts uploaded capsules into one `.ingest-tmp` folder under
  the capsule directory, whoever sends them. Single-tenant mode, the default, does not change.
